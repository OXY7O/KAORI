# KAORI Server Deployment Adapter

`deploy/server/` is the governed host deployment boundary for KAORI. The name is intentionally provider-neutral: the same contract applies to a VPS, dedicated host, virtual machine, or comparable Linux server that meets the documented prerequisites.

The deployment workflow supplies an immutable RC image digest and exact admitted source SHA. The adapter preserves pinned SSH trust, pre-migration backup, database migration, application/worker verification, and retained release-state evidence. Public Nginx/Certbot, certificates, DNS, and host 80/443 are outside the KAORI deployment boundary.

## Native secret ownership transition (#5632)

The maintainer has selected native-first OpenBao for the governed server as well as local installation. Routine post-install S3 and identity credentials must be entered once through KAORI domain workflows (#5631), not duplicated in ENV or manually entered in the provider by ordinary users. Native CLI remains an independent technical trust/recovery/diagnostic surface. The existing server adapter still uses its admitted ENV contract until the replacement is independently qualified; planned downtime does not authorize data reset, bypassed admission or direct production mutation. The review-only `deploy/env/native-startup.env.example` is a deployment output, not an active server mode. #5633 wires the five-scope protected contract into the production validator, Flask startup and database wait when explicitly selected; the default ENV mode remains unchanged. Do not activate a native server yet: the dedicated migrator, Redis server authority, provider registration, server Compose/deploy integration and paired recovery remain pending. Authenticated Redis server credentials, PostgreSQL bootstrap/migrator, OpenBao storage/TLS and recovery roots remain independently scoped. Server native lifecycle, optional UI activation, paired recovery, migration and cutover remain gated under #5632.

## Canonical files

- `compose.server.yml` — KAORI server infrastructure overlay.
- `deploy.sh` — canonical deployment entry point.
- `bootstrap-host.sh` — one-time host preparation.
- `backup.sh` / `restore.sh` — database backup and restore operations.
- `rollback.sh` — governed rollback support.
- `verify.sh` — internal runtime verification.
- `release-state.sh` — immutable release identity loading.

## Host bootstrap

Generate the deployment key on the operator laptop; the server bootstrap accepts only the public half and never creates or stores the private key:

```bash
ssh-keygen -t rsa -b 4096 -f ~/.ssh/kaori-deploy -C kaori-deploy
sudo ./deploy/server/bootstrap-host.sh --ssh-public-key-file ~/.ssh/kaori-deploy.pub
```

Keep the private key outside the repository and provide it only through the protected GitHub Environment used for UAT deployment. The bootstrap prepares Docker Engine, Docker Compose, the `kaori-deploy` identity, `/opt/kaori`, `/etc/kaori`, and `/var/lib/kaori` without overwriting an existing environment file.

## Environment-selected deployment target identity (App #5093 / #5094)

The protected `kaori/staging` branch routes its admitted signed RC to GitHub Environment `staging`. Protected `main` uses GitHub Environment `production` for independently approved stable publication. **An Environment is not a runtime slot count.** The operator configures the effective host, pinned SSH key/known-hosts, Compose project/service identity, deployment root, state/receipt, database/volume and network ownership, and provider-owned ingress. Multiple Environments can share an effective runtime; a single VM/IP can host more than one isolated runtime.

**Current tested default:** `kaori-production` Compose project, network, bundled PostgreSQL/Redis volumes, host config `/etc/kaori`, state `/var/lib/kaori/deploy-state`, backup `/var/lib/kaori/backups`, release root `/opt/kaori`, existing `app.kaori.cloud` edge. These are the present host configuration and rollback baseline, **not a release policy requiring a single server**. GitHub `KAORI_HOST*` variables select the remote VM and release root; the VM-local `/etc/kaori/deploy.env` remains the canonical configuration authority. For an explicitly provisioned alternate App runtime root `/opt/kaori/targets/<project>`, the workflow derives `/etc/kaori/targets/<project>/deploy.env` from the existing `KAORI_HOST_DEPLOY_ROOT` value—**no extra GitHub Environment variable**. The #5093 source adapter now accepts bounded `KAORI_COMPOSE_PROJECT`, network, instance/PostgreSQL/Redis volume, state, backup, trust and release-root settings, and validates their consistency **before Docker/database mutation**. A distinct runtime uses a reserved `kaori-app-*` project and separately prepared `/etc/kaori/targets/<project>`, `/var/lib/kaori/targets/<project>` and `/opt/kaori/targets/<project>` roots. Reusing a canonical database volume or state receipt under a distinct project is rejected.

**Operational UAT caveat (2026-11-22):** the #5093 target-selector source has been independently reviewed and admitted through protected `kaori/staging` and `main`, with both protected Environment registry/SSH/receipt read-only preflights PASS. **A distinct configured runtime has not received non-public deployment, database/volume isolation, health, recovery/rollback, provider-edge or Human UAT acceptance.** It does not provision a new host, initialize a target database automatically, or register a different public ingress. The shared-edge workflow deliberately refuses a distinct project until its provider-owned routing has separate approval. Simply changing a host/IP is **not** sufficient to prove operational target isolation. Issue #5094, blocked by #5093, will reconcile the signed Human Accepted digest to the **configured** `production` target: if already healthy at that digest with correct receipt, avoid a second deploy; otherwise deploy the same signed digest through the reviewed adapter only after target/rollback/provider-edge gates. No `single-slot`/`multi-slot` toggle, host-IP-count inference, implicit DNS change or new release engine.

The accepted `v0.3.0-rc.1` source, digest and owner Human Acceptance must not be silently reused to claim UAT of a later runtime-target adapter. Source admission and successful read-only Environment connectivity do not qualify a newly configured target for release. Until actual non-public operational UAT is completed and accepted, current-target behavior remains the only operationally verified path.

## Production provider trust and internal DNS

The governed server adapter mounts externally approved **public CA bundles**
from `/etc/kaori/trust` to `/run/kaori/trust`, read-only, for
`web`, `validation-worker` and `runtime-worker` only. The initial host
bootstrap creates the empty directory, **never a certificate or private key**.
Compose long bind syntax uses `create_host_path: false`; existing
servers that were initialized before this feature must provision the
empty directory before applying this newer Compose contract.
The base `/app/instance` named volume remains unchanged.

Optional trust/allowlist settings belong to `/etc/kaori/app.env` using
the safe blank values documented in `deploy/env/app.env.example`. LDAP
service-account credentials remain only in `secrets.env`. Corporate DNS
and directory PKI are authoritative; do not turn lab-only
`secrets/devcontainer/compose.host-overrides.yml` into the production
deployment input. The certificate currently used in local LDAP UAT was
self-signed without observed `CA:TRUE`; a successful local TLS handshake
does not approve it for normal production CA distribution.

See [Production internal DNS and provider CA trust](../../docs/operations/production-provider-dns-trust.md)
for the full operational configuration, certificate checks, render
inspection, service-scoped restart, rollback and future Kubernetes
reference. This change is not a live host deployment or DNS mutation.

## Bundled PostgreSQL identity boundary

The server adapter intentionally retains bundled PostgreSQL/Redis and the
existing `kaori-vps-postgres-data` volume. Bundled production now requires
three independent identities: an existing server bootstrap administrator
(`POSTGRES_USER`), a non-elevated database/schema owner `kaori_migrator`,
and a non-owner application `kaori_runtime`. The administrator secret is
service-scoped in `/etc/kaori/postgres-admin.env`, the migrator URL only in
`/etc/kaori/postgres-migrate.env`, and the runtime URL in
`/etc/kaori/secrets.env`. The one-shot migration service alone receives the
migration file; runtime services cannot inherit privileged PostgreSQL
credentials. Both new files are host-owned, mode 0600 and never embedded
in immutable release records.

A schema-empty bundled database can use the guarded first-run fast path:
set `KAORI_BUNDLED_FRESH_BOOTSTRAP=true` once in the host `deploy.env`,
prepare the two scoped role secrets, and run the existing governed deployment.
After read-only empty-state validation, it creates separate roles, migrates
under the owner, initializes the first administrator as restricted runtime,
and verifies ACL/immutable evidence before web/workers start. Keep the same
PostgreSQL volume; **never** `down -v` or recreate an initialized database.
Set the flag back to false after accepted first-run UAT.

An existing schema, unexpected owner, other active session or ambiguous role
state fails closed and must use the reviewed existing-state path instead.
See [`docs/operations/bundled-postgres-role-cutover.md`](../../docs/operations/bundled-postgres-role-cutover.md)
for first-run configuration, existing-data procedures, recovery and negative
acceptance evidence.

## Server-owned configuration

Real runtime configuration remains on the server under `/etc/kaori/` and is never copied into repository examples. The canonical application/deployment configuration is `/etc/kaori/app.env`, `/etc/kaori/secrets.env`, and `/etc/kaori/deploy.env`; PostgreSQL administrator/migration secret files are separately scoped to their services and retain restrictive file permissions. GitHub Secrets provide only the encrypted deployment credentials and pinned SSH trust material needed by the delivery workflow.

The application runtime and release state remain under `/opt/kaori` and `/var/lib/kaori`. Public exposure is a separate operator concern. An optional standalone reference is documented under `example/shared-edge/`; using it is not part of KAORI release success.  A temporary UAT installation may share the same physical VPS as a self-hosted `github-runner`, but identities remain separate: runner operations stay under `/opt/actions-runner`, deployment uses `kaori-deploy`, and SSH remains the deployment boundary. See `ops/github-runner/README.md` for the corresponding runner-side trust contract.

Runtime worker admission (`verify.sh`) requires the single Beat instance and checks all ten canonical Celery workers by their actual Docker hostname and configured Celery node prefix. One targeted JSON `active_queues` request must receive a nonempty queue list from **every expected worker**; a partial, malformed, or missing response fails the deployment before release state is committed. This retains the immutable image, database privilege, web readiness, backup and rollback checks. It replaces repeated untargeted broadcasts without suppressing any worker's verification. Capture elapsed time only on an authorized RC/UAT host run; the earlier 321-second verification window is a historical baseline, not a promised speedup. If the new destination mapping or broker inspection fails, diagnose safely and roll back the candidate under the existing release procedure; do not bypass admission to force an accepted release.

The repository workflow in `.github/workflows/deploy-staging-host.yml` is the staging deployment authority. It is **manual-only** on the current protected `kaori/staging` SHA with an explicit signed candidate tag; neither `kaori/uat-request` pushes nor ordinary source commits deploy this host. The existing configured staging target can be the same canonical runtime as production: operators must separately authorize any shared-host impact or verify a genuinely isolated target before dispatch. Do not deploy a mutable branch tag directly to the server. Every deployment uses an immutable digest, creates a pre-migration backup when state exists, verifies migrations and runtime health, and retains rollback evidence before public readiness is accepted.

Every canonical production application worker, including `registry-security-worker`, must appear in `compose.server.yml` with `env_file: !override` for split `app.env`, `secrets.env`, and generated `release.env`. The server deploy, verification, and database-restore paths must account for the same workers; otherwise Docker Compose can fall back to the deprecated `.env.production` file. The existing UAT deployment contract tests enforce that parity.

Persistent Docker volume names retain their established identities so renaming this repository boundary does not orphan existing staging data.

## PostgreSQL migration authority and DBA-owned databases — pending implementation

The current server adapter still assumes bundled PostgreSQL/Redis and runs the
Compose `migrate` service using existing application environment. **This does
not yet satisfy** the approved separation of runtime PostgreSQL credentials
from migration/DDL authority. Do not present current server mode as supporting
external DBA PostgreSQL or a validated least-privilege migrator.

The approved production target (#621, #622, #1439, #1440) supports two guarded
execution modes: (1) a one-shot migration process with a separate protected
DDL credential, and (2) DBA-executed reviewed SQL when DBAs do not provide
migration passwords. In both cases web/workers/Beat use only a non-owner
`DATABASE_URL`; the DBA owns server, database/role provisioning, HA, backup,
restore and remote storage. A runtime user/password is NOT a grant to perform
DDL, role creation or database backup/restore.

Refer to [DBA and bundled migration contract](../../docs/operations/postgres-dba-migration-contract.md)
for role/access matrix, required SQL package and proof of execution, security
gates and external-provider ownership. Implement this only via #1439/#1440,
with regression and production-like UAT before enabling on the server.

## Internal Secret Store candidate (not yet deployment-admitted)

See [Internal Secret Store PostgreSQL profile](secret-store/README.md) under #5202/#5200. This candidate does not modify the canonical deploy.sh path, does not start an OpenBao service automatically, and does not migrate current ENV configuration. PostgreSQL database/role/TLS, immutable image, initialization and recovery admission must pass before integration into the canonical bundle.

### Native server database delivery candidate (#5638)

The role boundary reads only the protected PostgreSQL runtime envelope for native one-shot role jobs, retaining independent administrator/migrator authority. The dedicated native migration command verifies the exact target and restricted migrator role, removes the migrator value from its process environment before constructing the qualified application, and uses the verified role only inside its foreground migration factory. Normal runtime processes cannot select that override via ENV. The server first-admin command supports a private interactive native prompt. These changes are source candidates, not permission to run against the active server. The native Compose/provider lifecycle, authenticated Redis server delivery, paired recovery and actual immutable image UAT must still be admitted.

The review-only `compose.native-startup.yml` overlays the existing server model: exact five read-only file binds for application processes, only the PostgreSQL envelope for the dedicated role jobs, separate migrator ENV only for migration, and independent Redis service ENV/ACL file. The runtime image includes the one-shot migration module. It replaces shared runtime secret ENV in the candidate services, not the canonical deploy invocation yet. Use target-private `KAORI_NATIVE_STARTUP_ENV_FILE`, `KAORI_NATIVE_STARTUP_DIR`, `KAORI_REDIS_ENV_FILE` and `KAORI_REDIS_ACL_FILE`. The Redis ACL and protected client payload must agree; the actual image UID, ownership, ACL and TLS/provider provenance must be independently verified. Fresh targets use Local storage until governed optional provider activation; existing S3 state must not silently fall back to Local. Do not load this overlay through the existing deploy script or switch active targets before full lifecycle integration (#5632).

## Explicit native server candidate selection (#5653)

The existing governed lifecycle remains ENV-compatible. An explicit
`KAORI_SERVER_SECRET_MODE=native-candidate` on a distinct `kaori-app-*`
qualification target fences the legacy deploy, verify, backup, restore and
rollback paths through their common target validator. A native database-only
restore or implicit fallback is not permitted. This mode is not an environment
name or production activation switch.

The canonical deployment entrypoint accepts a read-only preflight:

    bash deploy/server/deploy.sh --native-preflight IMAGE@sha256:DIGEST SOURCE_SHA RELEASE_VERSION

Select the distinct target's existing `KAORI_DEPLOY_ENV_FILE` and independently
prepare its configuration, reviewed private `candidate-release.env` in the
selected state directory (not the active release receipt), and exact local image before invoking the command. The preflight binds target-owned startup,
Redis, provider config/audit and trust paths, rejects the legacy shared secret
file and raw credential assignments, and uses Compose config --quiet across the
existing overlays. It never pulls an image, starts a container, initializes a
provider, modifies a release receipt or restores data. Host ownership and
actual runtime UID, TLS, authenticated Redis and exact material are verified
in subsequent operational admission; a render alone is not runtime evidence.
The candidate still requires dedicated storage/TLS, paired recovery and the
native host lifecycle before enabling any deployment mutation.

## Isolated native server lifecycle candidate (#5657)

On a genuinely virgin, independently prepared distinct native qualification
host, use the existing deployment entrypoint with `--native-install` and the
same immutable IMAGE SOURCE_SHA RELEASE_VERSION tuple as native preflight.
It retains a private pending receipt before mutation, starts PostgreSQL/Redis,
provisions restricted roles and dedicated TLS storage, and prompts for native
Shamir 3/5 initialization/unseal, exact material delivery and private first
administrator. It then registers the internal provider, starts application
services and reuses existing server verification. Keep the terminal private;
initialization material must never enter logs or chat. No automatic replay,
reset, cutover, or active release receipt is permitted.

The same tuple supports `--native-doctor`, `--native-stop`, and
`--native-start` for the exact qualified candidate. Stop fences web/Beat and
requires ten drained workers and empty ready broker before stopping services.
Start uses existing containers without recreation, original unseal shares and
verified provider identity. External writers must be independently excluded.
This is a bounded source candidate: host material preparation, independent
paired recovery, upgrade and actual human/runtime qualification are still
required before native server activation. Preserve pending state on failure.

## Native server paired recovery candidate (#5659)

The same immutable identity tuple supports `--native-backup`, and
`--native-restore` / `--native-resume` with an additional absolute checkpoint
directory. Backup proves all five native values match local delivery, drains
writers, stops the provider, captures application and encrypted provider data
plus persistent instance files, and stops the source. The owner-only manifest
pins exact images, source, cluster, five version references and a digest of
the application configuration. Raw ENV and startup envelopes, recovery shares,
and Redis broker data are not archived. Keep the exact application config
independently; restore refuses a mismatched fingerprint instead of defaulting.
Independent Redis and original runtime DB roots remain operator custody inputs.

Restore requires an unused target on the same host, original shares, matching
immutable identity/configuration and a stopped source under its own lifecycle
lock. It fences source activation before writes, prepares roles/storage, restores
both databases and the instance archive, then unseals and recovers exact native
values. A private data-ready receipt permits resume only before material
delivery has been attempted. Never repeat pg_restore after an interrupted
attempt or initialize the restored provider. Restore does not automatically
rotate a role or registration credential. Expired AppRole credentials need
a separately qualified repair. Independent rollback uses the old exact
source/image and its paired checkpoint, not an image-only in-place downgrade.
Source fencing is retained until a separately reviewed recovery disposition.
Forward upgrade and cross-host recovery, external object-store backup, actual
runtime admission and formal checks remain separate gates.

## Bounded native server upgrade and independent rollback (#5661)

Use `deploy.sh --native-upgrade OLD_IMAGE OLD_SHA OLD_VERSION NEW_IMAGE NEW_SHA NEW_VERSION` on a clean detached qualification checkout. Both exact images must already exist locally; the new source must descend from the old. Deployment/provider/startup changes or rewritten migration history require separate admission. The candidate graph is checked offline, then the paired checkpoint is captured and the source stopped. A private pending transition and previous receipt/checkpoint are retained before switching source and candidate identity. Only restricted migration and app recreation follow, with original provider identity, infrastructure container identity and worker/web verification before Beat. No active release receipt is written.

If the upgrade is incomplete, ordinary actions are fenced. Use `--native-stop-failed-upgrade IMAGE SHA VERSION` with the exact currently selected candidate identity after inspecting the pending transition. Partial worker availability requires independent drain rather than forced shutdown. Use `--native-rollback OLD_IMAGE OLD_SHA OLD_VERSION CHECKPOINT` on an independently prepared virgin target at the old source. It reuses paired recovery and the prior upgrade receipt, fences the stopped source and never downgrades in place. Resume uses the old identity and same checkpoint before material writes only. Ordinary restart invalidates the latest recovery eligibility pointer, not the checkpoint payload. One bounded upgrade per target until rollback disposition; no cross-host, production activation, or independent UAT claim.

## Canonical environment selector (#5663)

`./kaori setup` guides Development, Staging and Production selection. Existing
local commands and normal VS Code DevContainer remain unchanged. Governed
server selection requires explicit qualification and a distinct target. For
automation or read-only inspection, use the first-option environment selector:

    ./kaori preflight --environment staging --qualification --target kaori-app-example --image IMAGE@sha256:DIGEST --source SHA --release VERSION

The same identity options dispatch install, start, stop, restart, doctor,
backup, restore, resume, upgrade, rollback and stop-failed-upgrade to the existing
server adapter. Restore/resume/rollback additionally require --checkpoint;
upgrade requires --next-image, --to and --next-release. Mutations require a
private terminal. The selector never installs packages, writes credentials,
creates host roots, exposes ingress or activates a live environment.

Host preparation remains independently controlled: use the approved host
bootstrap only for its intended legacy/default host setup, not to prepare
native qualification paths on an existing runtime. Native qualification needs
separate target roots, exact local candidate images, approved CA/TLS, private
independent roots and a reviewed candidate receipt; dedicated native host
material preparation is still required. Selection of Production is not a
production cutover approval. Optional provider credentials belong to their
respective domain workflows, not the environment selector.

## Native qualification host preparation (#5665)

On an already prepared, dedicated Linux Docker host, an authorized host
administrator can use `./kaori prepare --environment staging --qualification`
with the target, image/source/release, three immutable infrastructure image
references, approved hostname/administrator email and absolute --tls-dir.
See `./kaori setup --help` for flags. Existing target parents under /etc/kaori,
 /var/lib/kaori and /opt/kaori must be administrator-created, root-owned and not
group/world writable. No existing target roots may be present. Use the exact
clean candidate checkout and locally available reviewed images. No pull,
package/SSH/firewall change or live release activation is performed.

The approved TLS input directory has `postgres/` and `openbao/` children,
each containing server.crt, server.key and ca.crt. Certificates must have
exact DNS SAN postgres and secret-store respectively, valid chain, matching
leaf key and at least 24 hours of remaining validity. No CA private key is
copied or generated. TLS issuance stays with the independent CA authority.
The preparer measures the real non-root application, postgres, redis and
openbao image identities; the qualification provider is explicitly run under
the measured UID/GID. Runtime-owned files are 0600, and protected directories
0700. The dedicated qualification host administrator retains filesystem
custody and uses the local rootful Docker daemon; no user-namespace remapping
or remote daemon. This is a bounded candidate decision, not a change to the
existing non-root governed deployment account. Do not use this path on an
active production host.

Fresh-only preparation generates five distinct independent roots, hashed Redis
ACL, Local report storage, exact virgin selectors and private candidate release
identity. It does not create shared secrets.env, root tokens, recovery shares or
an active release receipt. A partial target is retained; never rerun to
overwrite or regenerate. Before installation, independently preserve original
runtime-role and Redis roots and the exact application configuration through
approved protected custody. The fresh generator is not a recovery preparer:
a recovery target requires the original runtime/Redis credentials and matching
non-secret application config rather than newly generated replacements.
Preflight and actual runtime admission remain mandatory.

## Independent recovery host preparation (#5668)

Use the canonical `./kaori prepare-recovery --environment staging --qualification`
with the same exact image/source/release, infrastructure images, TLS inputs,
hostname and administrator metadata as prepare, plus --checkpoint and
--custody-dir. Both paths must be absolute, root-owned private directories.
The independent custody directory contains exactly app.env, postgres-runtime.input
and redis.env, owner-only 0600. Obtain these from approved protected custody;
never put them into the paired checkpoint, Git, CLI argument values or chat.
Preparation verifies every checkpoint checksum, the exact original app config
fingerprint and image/source contract, and imports the two original runtime
roots. It generates new independent DBA/migrator/storage roots. The exact
original public URL is retained; do not publish both targets at that URL.
This v1 profile supports original version-1 selectors on a same-host isolated
target only. The recovery intent binds the checkpoint manifest and refuses fresh
provider initialization; restore/rollback/resume require matching intent and
still independently enforce source lock, fence, virgin DB and native identity.
No restore or service startup occurs during preparation. Actual recovery and
configuration continuity remain subject to consolidated runtime qualification.

## Consolidated setup qualification (#5683)

The integration candidate is one stacked review against kaori/review/staging-uat.
Do not merge individual draft feature PRs into staging independently. Keep
the accepted Development target and existing production untouched. The
candidate includes the server native lifecycle and optional Report staging;
Report/Archive S3 active profiles remain fenced. The portable runtime
contract is documented in docs/DEPLOYMENT.md; Helm implementation is not
part of this source candidate.

Source-audit corrections: package independent publication operator modules in
the exact production image (no default writer mounts); compare actual image
IDs and persistent mount identities in addition to configured labels;
require empty broker ready and unacknowledged state before AND after worker
shutdown; use read-only, capability-dropped isolated instance archive
helpers; reject hardlinked receipt files; explicitly pin independent Local
Archive config on fresh preparation; use subsecond delivery metadata and
avoid redundant candidate AppRole login.

Qualification order (private terminal, dedicated disposable host, exact clean
checkout and independently reviewed local OCI digest for that checkout):
1. Confirm Docker/Compose version and target-specific root/CA custody. Use
   ./kaori setup --help, prepare, and preflight. Inspect rendered service
   topology without displaying resolved secret values.
2. Install isolated Local target, verify exact five-scope delivery, restricted
   DBA/migrator/runtime separation, provider TLS, login and ten worker queues;
   prove scheduled executions independently. Record only sanitized evidence.
3. Stop/start/restart and doctor; verify persistence and immutable identities.
4. Quiesce and backup; verify manifest. Prepare independent recovery target
   with original protected custody, restore/unseal, verify login and actual
   scheduling. Prove source fencing and rejection of replay.
5. Qualify bounded forward application/schema upgrade and independent
   old-image rollback on dedicated targets, including failed-upgrade state.
6. Separately qualify optional Report writer/UI handoff, scoped reader
   issuance/retirement and candidate probes. Do not activate optional storage
   until restart and paired recovery continuity and actual worker delivery
   are admitted. Archive/identity onboarding remains separate.
7. Human review, explicit disposable cleanup, existing Developer Check and
   Full Admission after CI HOLD is lifted. Official staging/UAT and main
   promotion remain governed. Kubernetes adapter qualification follows
   shared foundation acceptance.

No executable tests or live host operations are inferred from this source
audit. Record actual failures against #5683 rather than opening another
sequence of speculative implementation branches.

### Second consolidation audit increment (#5683)

Host preflight additionally requires root-owned independent app/release files,
trusted state parents and already present infrastructure digests. Lifecycle
revalidates target configuration under the exclusive non-truncating lock.
Native restore/compare checks the exact protected independent runtime DB root
against native material before writing any envelopes, alongside Redis root
validation. Upgrade verifies registration after schema migration; failed-upgrade
stop checks available broker state. Native worker admission compares each
actual reported queue to its explicit per-consumer configuration, including
distinctness. Legacy verifier queue behavior remains unchanged.

Use a dedicated administrator-owned checkout on the Linux qualification host,
not an elevated shell in a writable Windows-mounted worktree. Build/publish the
exact source into an explicitly authorized qualification registry and pull its
immutable OCI digest (or use an independently provided digest). A local tag or
image ID is not a registry manifest digest. Do not push to production registry
namespaces or substitute an older image. No automatic registry publication or
runtime UAT is included in this review candidate.

### Late pre-Beat installation continuation (#5683)

For a pending installation that reached all 14 original containers but failed
only in the runtime role verifier invocation, use `resume-install` with the
original image/source/release flags and explicit `--next-image`, `--to`,
`--next-release` for the exact clean repaired checkout and image. This bounded
path admits only the verifier and continuation plumbing delta, rejects any
existing Beat or prior repair attempt, checks original pending and host receipts,
revalidates native storage, registration, startup material and every original
consumer, drains workers, then recreates application services with the repaired
immutable image. No initialization, migration, grants, or admin bootstrap is
replayed. The attempt receipt preserves both identities; normal qualification is
committed only after full admission. An interrupted attempt is not retryable
without independent inspection. Do not hand-edit receipts or use this path for
an earlier failed provisioning boundary.

### Report candidate private S3 trust (#5675)

The isolated Report candidate defaults to SDK system trust. For an approved
private HTTPS S3 endpoint, set `REPORT_S3_CA_MODE=private-ca` in the target's
`report-candidate/settings.env` and independently deliver only the public PEM CA
bundle as `report-candidate/s3-ca.crt` (root-owned, regular, single link, 0644;
parent directory remains 0700). Never include a private key. The operator-only
CA overlay mounts that file read-only and sets `AWS_CA_BUNDLE` for the candidate
job only. It does not change the OpenBao CA, active Local profile, normal
consumers, or shared readiness. System mode rejects a stray CA file; private
mode requires an explicit HTTPS endpoint and a validated CA bundle. Receipt
identity binds the trust mode and SHA-256 of the public bundle; changing trust
invalidates staged evidence. TLS hostname and certificate verification remain
required. A TLS proxy terminating into HTTP is a bounded lab topology, not
end-to-end TLS or production admission. Exact source/image admission still
applies; do not retrofit a qualified runtime or edit its receipts.

### Refined fresh setup boundary (#5683 / #5727)

Fresh server installation initializes only the required platform trust and
registration boundary; it no longer plans LDAP IDs or enrolls optional static
Report/Archive/LDAP readers. Keep Local storage on fresh installation. Ordinary
static credential onboarding belongs to the KAORI UI, after its functional
qualification. Existing admitted native profiles and independent recovery remain
unchanged. Ordinary production validation continues to reject database S3 revision selectors.
The explicit isolated Report candidate trial below is the only bounded successor
path; it is not governed deployment admission. No live deployment is authorized.

### Coordinated Report database candidate transition (#5813)

The accepted 26/26 disposable run at `820aee02f872d83188090e937927338de1398b10`
qualifies the application credential/adapter, Redis readiness and separate
PostgreSQL/Local artifact recovery. It does not authorize production cutover.
This trial reuses the existing native lifecycle and is restricted to an
independently restored, isolated native server candidate whose predecessor
is still stopped and fenced by the existing paired native recovery contract.
Use the exact clean review source, locally available immutable matching
application image, and the same approved, independent Report HTTPS bucket
with system trust and Local Archive. Do not use an active production host.

The consolidated operator sequence is:

1. Prepare/install the isolated source with the existing native setup command
   and exact immutable identity. Use the Report Storage UI to save and verify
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


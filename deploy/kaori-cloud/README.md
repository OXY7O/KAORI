# KAORI Cloud deployment operations

This directory is the first-party operational orchestration boundary for the shared KAORI Cloud host (issue #6278, under #619). It is not a customer deployment profile, a second installer, or a replacement for the canonical server adapter in `deploy/server/`. Do not include host-specific tooling in the general installation bundle.

## Ownership and scope

The first-party host runs the Application alongside independently owned Website, Docs, analytics, shared public edge, and CI runners. Only the disposable legacy Application deployment is in scope for the one-time clean replacement. The general Setup Wizard, CLI, portable ENV contract, database profiles, and native secret-store lifecycle remain authoritative. Host-specific needs must not change those product contracts unless a separately reviewed general defect requires correction.

The maintainer's 2026-12-09 decision authorizes discarding legacy Application data for this replacement: no new legacy backup, legacy migration, or legacy rollback. This exception is limited to the existing pre-release Application instance. It does not waive normal product backup, recovery, upgrade, credential custody, or release controls for the new instance or other deployments. Use forward correction on failure; do not replay partial bootstrap writes or manually edit lifecycle receipts.

| Resource boundary | Disposition |
| --- | --- |
| Compose project `kaori-production` and dedicated application network | Remove only after live ownership checks |
| Named volumes `kaori-production-instance`, `kaori-vps-postgres-data`, `kaori-vps-redis-data`, `kaori-vps-acme-webroot`, `kaori-vps-letsencrypt` | Remove only with matching project labels and no foreign consumers |
| Legacy release/configuration/state under `/opt/kaori/releases`, `/etc/kaori`, `/var/lib/kaori/deploy-state` | Remove individually verified legacy paths; never remove target parents indiscriminately |
| Legacy Application database dumps and obsolete secret configuration copies | Discard only positively identified Application-owned files |
| Unlabelled volumes, rehearsal artifacts and mixed backup directories | Preserve until independent ownership is established |
| Website, Docs, analytics, runners, shared deployment identity and caches | Preserve |
| `edge-public`, shared Nginx/Certbot, DNS, TLS and edge-owned historical backups | Preserve; independently reconcile the Application route |

Inventory evidence belongs in the authorized operator environment, not in this public repository. Never commit actual ENV files, tokens, recovery shares, host identifiers, private keys, SSH credentials, or raw host logs.

## Execution sequence and gates

1. Admit the exact native release source through the protected staging flow and publish an immutable signed RC. Keep #6026 independent of this operational workstream. Verify the candidate bundle, image digests, source SHA and release identity.
2. Establish explicit hosted installation authority. The current isolated native qualification path is not permission to activate the live public runtime. Verify the supported native lifecycle and target ownership before authorizing decommissioning.
3. Fence legacy automatic and manual Application deployment dispatch; verify no in-flight deployment, maintenance job, or writer can recreate the legacy project. Do not disable unrelated runner services. Coordinate a maintenance window and check host CPU, memory, disk and competing workloads.
4. Revalidate the live resource allowlist, all container mounts (including stopped containers), volume labels/consumers, network membership, mount boundaries, and edge dependency. Refuse unexpected ownership or resources. A destructive helper must default to inspection, require an explicit target and separate confirmation, and stop on failure. Never use global prune or wildcard deletion.
5. Remove only verified legacy Application resources. Retain shared edge infrastructure, unrelated backups, and the shared deployment identity. Verify absence of the legacy runtime and health of all unaffected services before installation.
6. Install the fresh bundled profile using the exact admitted native CLI/Setup Wizard and installer bundle; keep secrets and initial administrator/recovery inputs in private operator custody. Use target-specific configuration and state under the canonical target roots. Do not transplant the old ENV or data. Qualify native readiness, workers, single Beat, database role boundaries, OpenBao and restart behavior before public activation.
7. Use the existing standalone Shared Edge publication authority (`example/shared-edge/` and the installed edge runtime), not a duplicate Nginx/Certbot implementation. Attach only the healthy frontend to the shared network. Reconcile the application route and verify existing routes are unaffected.
8. Reconcile first-party release automation using the existing configured-target, immutable artifact and admission contracts. A qualification receipt is not an active release receipt. Keep automatic deployment disabled until its native adapter, identity, recovery contract and actual hosted UAT are admitted. Never bypass guards to force activation.
9. Record sanitized hosted evidence: source SHA, RC, image digest, target, CLI/doctor results, application login, worker/Beat health, provider synchronization, public route and unaffected-service checks, and explicit human acceptance. Failure remains BLOCKED.

For the unused pre-release instance, the maintainer explicitly changed the sequence on 2026-12-10: Application downtime is acceptable and the legacy Application may be discarded before its replacement is operationally ready. The operator completed that scoped cleanup; the exception does not relax shared-resource ownership, writer exclusion, or native activation requirements. See #6280 for execution evidence. Do not recreate the legacy runtime or re-enable legacy deployment automation.

The legacy `deploy-staging-host.yml` adapter rejects both the retired first-party root `/opt/kaori` (including its implicit default) and the permanent Cloud deploy root `/opt/kaori/targets/kaori-app-cloud` during deployment input validation, before SSH or artifact transfer, for manual and automatic dispatch alike. Distinct legacy targets retain their existing scope. Keep protected staging automation disabled until the native adapter is admitted. Native upgrade dispatch requires a separately admitted adapter under #6282.

## Permanent first-party native installation (#6281)

The private Cloud target is `kaori-app-cloud`; configuration, state and runtime use the existing target roots under `/etc/kaori/targets`, `/var/lib/kaori/targets` and `/opt/kaori/targets`. Use a clean exact-source checkout, matching GHCR image and pinned bundled PostgreSQL, Redis and OpenBao images. Root-owned canonical parent directories are required. The first-party CLI is `./kaori install --cloud --target kaori-app-cloud` with the existing immutable artifact, hostname (`app.kaori.cloud`) and administrator inputs. It invokes the canonical host preparation, preflight, bundled bootstrap and doctor; it refuses UAT targets, External PostgreSQL, loopback access, customer bundles and conflicting registry identities. No automatic replay or active release receipt is created. Start, stop, restart and doctor reuse the private native lifecycle. Public Shared Edge publication and governed upgrades remain separately admitted.

The automatic internal PKI uses the existing 30-day CA and 14-day leaf certificate lifetime for the current prerelease native runtime. The Cloud target is explicitly bundled-only at the shared PKI helper. Long-lived operation requires admitted certificate renewal/rotation before expiry; this change does not implement rotation. A failed host preparation retains its pending marker and must not be replayed over partial state. An operator may discard an independently verified virgin, unused failed target before a fresh attempt; never discard initialized provider/database state or independent custody.

## Published frontend lifecycle identity (#6293)

Shared Edge remains the sole publication owner. For the permanent Cloud target,
ordinary native start, stop and doctor admit either the exact private network
alone or that network plus `edge-public` on the web service with alias
`kaori-web`. Infrastructure, workers, Beat, isolated targets, initial installation
and pending-install continuation retain strict private-only checks. The lifecycle
does not attach, detach or recreate the shared edge. Use the existing edge
publication authority and verify its route separately. The exact source/image
binding remains mandatory. For hosted diagnostic evidence only, an operator
may invoke `./kaori doctor --cloud --target kaori-app-cloud --image IMAGE
--source INSTALLED_SHA --release VERSION --to REVIEWED_HOST_SHA` from the
exact clean reviewed descendant checkout. The host-only delta allowlist excludes
application, migrations, Compose, infrastructure, dependencies and preflight
changes. The existing qualification receipt, installed image, provider and
runtime verification remain authoritative. This action can run the existing
temporary verification proxies, but cannot start, stop, upgrade or repin the
installed application. Only use an independently admitted host source. Upgrade,
restart on a different source and unattended delivery remain separately fenced
under #6282.

## Cloud release upgrade preflight (#6295)

After exact source admission and signed RC publication, use the reviewed,
clean detached **candidate** Git checkout containing this action. The original
installed source/image and its private qualification remain authoritative.
The candidate tag must already resolve locally to the candidate source; the
operator must independently verify its signed immutable GHCR artifact before
pulling it. No Git fetch, pull, signature verification or credential input is
performed by this command.

```bash
KAORI_DEPLOY_ENV_FILE=/etc/kaori/targets/kaori-app-cloud/deploy.env \
  bash deploy/server/deploy.sh --native-cloud-upgrade-preflight \
  INSTALLED_IMAGE INSTALLED_SHA INSTALLED_RC CANDIDATE_IMAGE CANDIDATE_SHA CANDIDATE_RC
```

The existing lifecycle lock, qualified installed identity, frontend network
exception and provider UUID/seal are checked. The shared native upgrade guard
checks immutable image metadata, exact tag and ancestry, reviewed host-only
changes, unchanged infrastructure/startup authority, unchanged old migration
history and the candidate Alembic graph offline. This bounded Local Cloud
preflight does not stop services, capture a checkpoint, repin receipts, run
migrations or activate a release. Its success marker explicitly states
`UPGRADE_ELIGIBILITY=NOT_ADMITTED`. The existing isolated upgrade still
requires unchanged deployment authority. The first actual Cloud upgrade and
unattended delivery remain fenced pending #6295/#6282 acceptance.

## Native Cloud upgrade execution candidate (#6295)

The integrated lower-level `--native-cloud-upgrade` action is a candidate,
not an operationally admitted deployment. It reuses candidate preflight,
physical capture and isolated replay, then repins only the application
release, runs the existing migration/validation path, starts web and ten
workers before Beat, and commits exact new qualification. Infrastructure
container identities, startup selectors and provider UUID/seal are preserved.
Every previous qualification, physical-derived archive and transition remains
in private per-checkpoint history; failure retains the global fences.

An independent reviewed recovery admission is required before this action
can enter writer drain. The root-owned `native-cloud-upgrade-admission`
policy is bound to the implementation tree, unchanged configuration and
provider UUID, and the reviewed #6295 evidence comment. It is an operator
approval policy, not a recovery proof or a CI-generated receipt. **Keep it
absent until independent physical recovery and permanent-source recovery
handling are accepted.** Do not configure automatic staging yet. The
existing isolated one-shot upgrade and offline restore are unchanged.

## Native delivery host delegation (#6282)

Keep the existing non-root `kaori-deploy` SSH identity. After review and
source admission, the host administrator installs the exact approved
`deploy/server/native-cloud-delivery.sh` as
`/usr/local/sbin/kaori-cloud-delivery` (root:root, 0755). The host's
sudoers policy must allow only the fixed command with no command arguments:

```sudoers
kaori-deploy ALL=(root) NOPASSWD: /usr/local/sbin/kaori-cloud-delivery ""
```

Validate the policy with `visudo` before activation. The workflow sends four
newline-separated identity fields, never a shell program or an unseal share.
Do not grant root SSH or generic passwordless Bash. Do not change existing
private native configuration/state ownership to the deployment user. The
dispatcher rejects stale staging, wrong artifact provenance, unsafe checkout
ownership, an unreviewed dispatcher update and pending lifecycle transitions.
The staging mutation job has a 60-minute deadline to accommodate physical
capture, WAL replay and per-service verification. Cancellation after migration
is not permission to rerun migration or remove a fence; reconcile the installed
candidate and retained transition evidence under the host lifecycle lock.
Shared Edge scripts/configuration must already be root-trusted; no automatic
permission changes. Keep the upgrade admission policy absent until recovery
and controlled upgrade are admitted. This host-side installation is separate
from application release activation.

## Routine release checkpoint boundary (#6295)

The existing paired checkpoint remains a quiesced application/provider backup.
Its payload writer requires exactly PostgreSQL and Redis running before and
after capture; the provider, web, workers and Beat must be stopped. The
existing source-stop, certificate custody, private checksum manifest and
independent restore contract remain unchanged. Separating payload creation
from shutdown does not qualify an online provider checkpoint.

Routine unattended app/schema delivery must avoid restarting the Shamir-sealed
provider, but preserving its running state is not sufficient to prove a
recoverable application/provider pair. Before admitting that path, prove
cross-database consistency, immutable startup selectors, external-writer
exclusion, provider state and recovery on an independent target. If a provider
restart is required, the deployment remains operator-assisted. Never transfer
unseal shares into GitHub Actions, substitute a database-only backup, or
silently reuse the quiesced checkpoint format for a live provider. Existing
qualification, one-shot upgrade and automation fences remain in force.

### Rejected candidate: bounded PostgreSQL write fence

The bundled provider stores encrypted values in
`kaori_secret_store.public.openbao_kv_store`; the application uses a separate
database on the same PostgreSQL instance. Two independent logical dumps must
not be assumed to share a transaction snapshot. The candidate is to drain
application writers, verify external writer exclusion, acquire a bounded
`SHARE` lock on the exact provider storage table, capture both logical
payloads while writes are excluded, and release the lock before any migration
or runtime verification. PostgreSQL permits concurrent readers under this
lock, but provider writes may wait; live OpenBao health, lock duration and
recovery must be verified on an isolated target. A failed or expired fence
must not make any payload eligible for recovery. The actual provider
continuity gate failed under a waiting writer; this candidate is rejected
for unattended provider-preserving release upgrades. Do not dispatch
capture or migration using this mechanism.

The real PostgreSQL integration tests under #6295 use two uniquely named
disposable databases in the existing isolated CI fixture. They exercise
read access, write exclusion, contention and rollback of the lock, and the
failure to import a snapshot from a different database. These are mechanism
tests, not evidence of actual OpenBao backup or restoration. No live-provider
capture action, eligible receipt, shared-edge mutation or upgrade dispatch is
introduced in this increment. The offline checkpoint format remains unchanged.

### Isolated provider-preserving rehearsal gates

Fence termination and idle-transaction expiry must be treated as loss of
capture authority, even if both dump commands return successfully. The
PostgreSQL fixture exercises both failure modes and verifies that the
original fence connection is invalidated and writes resume. A successor
capture implementation must use a hard elapsed-time deadline covering both
dumps, check the original lock-owning transaction before accepting either
payload, and discard eligibility on loss, timeout or ambiguous completion.
An idle timeout alone is not a hard capture deadline.

Qualify the following in order using a fresh, independently owned disposable
native target and the existing pinned provider, PostgreSQL, TLS, role and
operator-custody contracts. Do not use the permanent Cloud target or copy
its state. This is an acceptance matrix, not an executable online checkpoint
or authorization to bypass the existing lifecycle.

| Gate | Required runtime evidence |
| --- | --- |
| Preflight | Exact source and image digests, isolated project and database ownership, private networking, original independent Shamir custody, active provider UUID and exact startup selectors |
| Writer exclusion | Drain app writers and exclude external writes; acquire the provider fence with NOWAIT; confirm the original transaction owns the expected table lock |
| Provider continuity | Under the bounded fence, measure authenticated read and health behavior, observe contention from a synthetic provider write, and verify no restart, seal or identity change |
| Paired capture | Use the canonical PostgreSQL container's matching-version dump tools and existing private payload contract; record both archive identities, checksums and elapsed fence duration; verify continuous fence ownership until capture is complete |
| Failure cases | Existing writer, lost lock session, deadline, failed dump and ambiguous completion must produce no eligible checkpoint or migration dispatch; verify writer release and provider health |
| Independent recovery | Fence and stop the disposable source before restoring into independently prepared empty storage; use original shares under human custody, verify original provider UUID, startup values/selectors, synthetic app/provider consistency and existing recovery admission gates |
| Operational acceptance | Observe post-fence provider writes and service recovery, preserve sanitized evidence only, obtain independent review; retain default-off automatic deployment |

The existing native-server-v2 writer and restore path require the stopped
source boundary. No live capture format, runtime action, or recovery
eligibility is implemented by this matrix. Do not pass an experimental
archive into the existing restore command as an admitted native checkpoint.
Actual provider health, backup and independent restoration remain pending
until separately implemented and exercised. Use the existing native
[recovery authority](../server/secret-store/INDEPENDENT_RECOVERY.md) and
[lifecycle guidance](../server/secret-store/LIFECYCLE.md) for the isolated
target and independent custody; never initialize a restored provider.

### Disposable CI provider continuity rejection

The existing Full Admission functional lane starts a pinned OpenBao 2.7.3
server with dedicated disposable PostgreSQL storage on an internal
Compose network. The focused Developer Check starts it for the checkpoint
test selection. No host ports, hosted credentials, mounted application
state, deployment workflow or production recovery inputs are used. The
fixture explicitly opts in; a non-CI invocation skips the provider case.

The synthetic fixture creates a virgin Shamir provider in memory, initializes
one synthetic KV path using a scoped token, and checks the active cluster
identity, authenticated read access before contention, actual provider-side
PostgreSQL write contention, bounded SHARE lock ownership, the observed
read-timeout failure mode and recovery after release.
The generated single-share custody and root/token material are disposable
test-only inputs; never use real recovery material, publish tokens, or
persist it outside the fixture. The fixture deliberately uses private
cleartext transport and does not exercise production TLS, audit devices,
native startup selectors or the independent operator custody workflow.
CI teardown destroys its disposable storage.

Initial actual CI execution (#6299, candidate `7a5a2a8`,
[Developer Check 48678485448](https://github.com/OXY7O/KAORI/actions/runs/48678485448))
started the pinned provider and reached the authenticated KV read, but
the GET exceeded the three-second read budget. The original failure did
not distinguish the before-writer and waiting-writer read phases.
Diagnostic candidate `6d40f84`
([Developer Check 48684814511](https://github.com/OXY7O/KAORI/actions/runs/48684814511))
isolated the failure to `fenced-with-waiting-writer`: baseline and
pre-writer fenced reads succeeded, a provider RowExclusiveLock was
observed waiting, and the health endpoint still reported the active
cluster; the authenticated KV GET timed out at three seconds. Both CI
routing contract fixes passed; focused pytest reported 8832 passed,
23 skipped and one failed provider case. This establishes the
availability failure, not the exact internal OpenBao lock implementation.

Retain the negative regression as
`test_openbao_rejects_share_fence_continuity_when_writer_is_waiting`.
It must reproduce the bounded read timeout while the original fence
remains owned, show that direct SQL reads still work and verify recovery
after release. An unexpected successful read requires reassessment, not
automatic admission. A passing rejection test records a disqualified
mechanism; the positive provider continuity gate remains unsatisfied.
Do not extend the timeout or accept degraded reads merely to pass CI.

### Successor investigation

Before any online checkpoint implementation, evaluate a nonblocking
consistent capture using PostgreSQL-native physical backup/WAL recovery
of the common cluster, or a separately proven semantic quiescence
boundary with consistent logical snapshots. Neither is admitted by this
finding. A physical backup changes recovery scope to the entire database
cluster (including roles and unrelated databases), and requires exact
version, isolated restore, WAL completeness, access restrictions and
cross-domain consistency evidence. Logical snapshots require proof of
application/provider semantic consistency despite provider mutations.
Keep the existing stopped-source checkpoint and independent operator
custody authoritative until a successor passes the full recovery gates.
No routine Shamir input may enter automation.

### Disposable physical checkpoint mechanism rehearsal

The existing focused and Full Admission functional gates execute
`.github/ci/rehearse-physical-checkpoint.sh` inside the dedicated
`checkpoint-postgres` service before the actual OpenBao regression.
Only the explicit disposable fixture is permitted; no mounted production
storage, external database, host port or recovery credential is used.

The candidate uses matching PostgreSQL 17 tools, a fixture-only
non-superuser replication role and `pg_basebackup` with streamed WAL
and SHA256 manifest checksums. It observes backup progress and commits
synthetic marker changes in two databases while files are streamed.
`pg_verifybackup` must accept the intact backup and reject both an
altered file and missing required WAL before restoration. A second
PostgreSQL process uses a temporary data directory and private Unix
socket only. The restored cluster must include the during-capture changes,
exclude later source changes, preserve cluster identity and replication
role scope, and leave the original source running. No backup data is
published; cleanup stops the disposable restore process and removes its
temporary directory. This is mechanism evidence, not a durable eligible
checkpoint or independent target restoration.

The test intentionally precedes OpenBao initialization and uses synthetic
markers, not real provider contents. Passing it establishes a PostgreSQL
candidate mechanism, not OpenBao continuity or semantic consistency.
A subsequent isolated rehearsal must demonstrate actual provider reads
and writes during capture, a real app/provider consistency boundary,
bounded resource impact, backup custody, and independently restored
provider identity and selectors using original operator-controlled shares.
The production replication role, network/TLS policy, storage encryption,
WAL retention and cluster-wide data access remain unadmitted.

### Actual OpenBao physical-capture continuity candidate

After the synthetic mechanism rehearsal, the existing CI PostgreSQL service
runs the same backup/verification script in explicit provider-observation
mode. The opt-in pytest module initializes one virgin pinned OpenBao
2.7.3 fixture, sharing a scoped synthetic token between the existing
SHARE-fence rejection and the new continuity case. The two cases use
distinct KV paths. The worker waits for the committed synthetic request
in the fixture-only coordination table, not a production signal or
credential. Both CI lanes require the worker exit status as well as
pytest success; missing observations, timeout or incomplete verification
fail the gate.

The new case requires three successful active-health, authenticated KV
write and read-back cycles bracketed by the same PostgreSQL base-backup
streaming PID, using the existing three-second request timeouts. It
continues health/read probes while manifest/WAL verification and socket-only
restoration finish, then requires successful post-capture write/read.
The restored PostgreSQL copy must contain the committed observation and
nonempty encrypted provider storage, not the later source-only completion
state. Original synthetic marker replay and negative integrity cases remain
mandatory. No provider secret, token or backup bytes are published.

The live provider test reads back a unique synthetic witness, records that value
in both fixture databases before the end of the same observed backup, and checks
that both copies recover together without their post-backup source-only updates.
This checks replay of one linked observation, not a cross-database transaction
or decrypted OpenBao recovery.

The disposable restore now starts a separate instance of the same pinned
OpenBao image. Its internal-only listener is reachable by the test client,
not by the source provider, and its sole PostgreSQL route is a shared Unix
socket backed by the quarantined copy. That socket accepts the fixture's
scoped provider role with password authentication; it does not expose the
source socket or the backup directory.

The restored provider must already be initialized and sealed. The test
unseals it with the original synthetic share held only in the test process,
checks the expected cluster identity, rejects an unauthenticated read,
and uses the original scoped token to read the captured witness. The
source writes and returns a different value before the restored read and
still returns that value afterward. A green SQL restore without the
authenticated provider proof cannot complete the worker. The test never
exports the share, token or witness in logs or artifacts.

The versioned fixture stores the selected KV v2 version with the witness in
both synthetic databases. The restore worker reads the application reference
back from the quarantined PostgreSQL copy, verifies it against the captured
provider observation, and relays only the synthetic version number to the
test. The recovered provider must read that exact version and reject the
newer version that was successfully written and read on the source after
capture; a current-value read alone is not sufficient. This does not test the
real native startup selectors or production application write ordering.


A pass would prove recovery of one correlated synthetic witness and
sampled availability during capture. It would not establish general
cross-database atomicity, operational recovery from independent operator
custody, a real hosted restore, production TLS/audit/resource impact or
permission to migrate. The source provider is not stopped, sealed or
restarted by the rehearsal.

Neither this candidate nor the earlier negative evidence admits a live
checkpoint format, migration dispatch, hosted UAT or automatic staging
deployment. The existing offline recovery authority remains unchanged.

### Native operator qualification handoff

Use the [native recovery qualification plan](NATIVE_RECOVERY_QUALIFICATION.md)
to separate CI mechanism evidence, bounded disposable native recovery and
an independently accepted hosted rollout. Public restore dispatch and
runtime admission remain fenced.

## Native physical checkpoint capture candidate (#6317)

The explicit lower-level `--native-physical-checkpoint-qualification` action is
limited to the already qualified nonpublic bundled Local
`kaori-app-uat-recovery-source-ID` target. It is not a second installer or
ordinary Cloud backup. Use the exact clean admitted signed release checkout,
matching image and a private root terminal, independent disposable shares,
approved sensitive archive storage and a maintenance window:

```bash
KAORI_DEPLOY_ENV_FILE=/etc/kaori/targets/kaori-app-uat-recovery-source-ID/deploy.env \
  bash deploy/server/deploy.sh --native-physical-checkpoint-qualification \
  IMAGE@sha256:DIGEST SOURCE_SHA RELEASE_VERSION
```

The target-specific lifecycle lock and durable attempt fence precede writer
drain. Verify the dedicated PostgreSQL 16 or 17 database/tablespace inventory and
disk budget. Reuse the existing local DBA connection and matching
`pg_basebackup` with streamed WAL, `pg_verifybackup`, protected startup
material checks and instance archive. PostgreSQL, Redis and OpenBao remain
running; compare container identity/start times/restart counts and provider
UUID/seal/material before and after capture. This is not a continuous
latency or external writer-exclusion guarantee. The operator must exclude
external writers before confirming.

The private `physical-candidate.*` archive includes the full cluster,
including role verifiers and PostgreSQL TLS private material. Do not export
it to CI, chat or an unapproved storage destination. The archive is not
`native-server-v2`, does not update the logical checkpoint pointer and
cannot authorize restore or migration. A successful capture emits
`NATIVE_PHYSICAL_CHECKPOINT_CAPTURE=PASS; RUNTIME=FENCED; RECOVERY_ELIGIBILITY=NOT_ADMITTED`.
The application remains stopped and the durable fence retained even on
failure; no automatic retry, restart, in-place restore or manual fence
deletion. Independent physical restore, original operator custody,
actual hosted evidence and explicit repeatable release integration remain
required under #6295. Never run this against permanent Cloud.

### Physical archive replay proof (#6295)

On the same exact disposable source, after the capture receipt exists, run
the explicit proof action in the private operator terminal:

```bash
KAORI_DEPLOY_ENV_FILE=/etc/kaori/targets/kaori-app-uat-recovery-source-ID/deploy.env \
  bash deploy/server/deploy.sh --native-physical-restore-proof \
  IMAGE@sha256:DIGEST SOURCE_SHA RELEASE_VERSION
```

This revalidates the captured manifest and source binding and replays the
archive using the same pinned PostgreSQL image and matching source major version with an anonymous disposable
volume and network disabled. It checks required WAL, original system
identifier, application migration metadata, bundled provider registration
and presence of encrypted storage. No original volume is mounted and no
OpenBao, web, workers or Beat are started in the proof container. Both
attempt and verified evidence are bound to the captured manifest. Do not
retry a failed proof automatically. The sensitive archive stays private;
the proof container is removed at exit.

The isolated replay exports both logical database payloads from one recovered
cluster. After proof, it stops only the disposable source and publishes a
private physical-derived manifest bound to the original parent digest and
source certificate evidence. Reuse the existing independent recovery host
preparation and restore qualification with the printed derived path, not the
raw physical tar. The offline format and pointer remain unchanged.
PostgreSQL replay alone grants no production upgrade or rollback eligibility.
See [native recovery qualification](NATIVE_RECOVERY_QUALIFICATION.md).

## Implementation boundary

This directory contains the first-party boundary and narrowly scoped legacy inspection/cleanup planning. The canonical server installer owns native installation. Subsequent issue-owned increments may add release/edge reconciliation helpers only when existing tools cannot perform those functions safely. Reuse existing CLI, server verifiers, edge tooling, and CI gates. Do not introduce a second runtime Compose model or redundant validation framework. A one-time cleanup helper is never a normal installer, CI job, or general lifecycle command.

## References

- [Server deployment adapter](../server/README.md)
- [Release governance](../../docs/deployment/RELEASE_GOVERNANCE.md)
- [GitHub Actions CI/CD](../../docs/setup/GITHUB_ACTIONS_CI_CD.md)
- [Shared Edge Operations](../../docs/deployment/SHARED_EDGE_OPERATIONS.md)
- [Native installation workstream](https://github.com/OXY7O/KAORI/issues/5636)
- [Server deployment authority](https://github.com/OXY7O/KAORI/issues/619)

### CI-only credential observation boundary (#5117)

The Cloud candidate startup-authority delta guard excludes the exact
`scripts/environment-credential-preflight.sh` path because it is a CI-side
credential and runtime observation client, not a host startup or image runtime
script. All other existing script, Compose, Dockerfile and infrastructure
boundaries remain enforced. This exception does not authorize stable runtime
convergence or change the separate root-owned Cloud admission policy.

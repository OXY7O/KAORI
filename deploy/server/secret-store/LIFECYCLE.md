# Consolidated local deployment lifecycle (#5577)

Scope: isolated DevContainer review lane, not governed production deployment.
Use [FRESH_INSTALL.md](FRESH_INSTALL.md) for the first target. Every operation
uses the same explicit checkout/project and private credentials. Source,
cluster UUID and pinned OpenBao image are distinct identities. No reset,
implicit migration, implicit role rotation, or existing-volume deletion.

## Four scenarios

| Scenario | Entrypoint | Admission boundary |
| --- | --- | --- |
| Fresh | lifecycle.sh fresh PROJECT PORT | New project, DB, TLS and app admin; native init/unseal; bootstrap then resume |
| Existing | lifecycle.sh start PROJECT; resume PROJECT | Same source, existing DB, same provider UUID, unseal if needed |
| Upgrade | lifecycle.sh upgrade PROJECT TARGET_SHA | Reviewed descendant app source, quiesced paired checkpoint, existing migrator, no admin reset |
| Recovery | lifecycle.sh prepare-recovery PROJECT PORT; restore PROJECT CHECKPOINT | Independent empty target, exact checkpoint source/image, original recovery shares |

Use the shell wrapper from the Linux checkout. Do not invoke the normal
VS Code Reopen in Container flow for an isolated target. The original
kaori-dev is never selected by this wrapper.

## Fresh and existing

After fresh pre-init, use native OpenBao status and init/unseal under
independent human custody, then:

    bash scripts/devcontainer/lifecycle.sh bootstrap kaori-dev-fresh-01 "$CLUSTER_ID"
    bash scripts/devcontainer/lifecycle.sh resume kaori-dev-fresh-01

Bootstrap records the UUID only after canonical registration verifies.
Resume checks the existing PostgreSQL schema/TLS, current migration heads,
runtime ACL and exact registered provider before named workers start.
Fresh, start, resume, upgrade and restore run the canonical frontend preparation
and verify CSS/vendor assets through the isolated Node builder. This is a
readiness gate, not an application migration; no generated CSS is committed.
Vendor/font generation is isolated in the target's private frontend directory;
workspace and workers mount it read-only. The source integrity guard remains
strict. If an earlier UAT build changed tracked vendor files, inspect the diff
and restore only confirmed generated files from HEAD before upgrading.
Do not reset unrelated tracked changes or commit generated drift. The runtime
cache is reproducible and not part of the recovery checkpoint. The committed
vendor snapshot is reconciled separately via the maintainer vendoring flow.
The supported local web entrypoint is now:

    bash scripts/devcontainer/lifecycle.sh web kaori-dev-fresh-01

It checks native identity/unseal, canonical registration, schema/TLS and
running named workers, then verifies frontend assets before starting Flask as
vscode. Stop with Ctrl+C before backup/upgrade. Raw Compose exec remains a
trusted developer debugging escape hatch, not deployment admission. Worker
startup is not proof of actual queue execution. Native sealed/unavailable
status is explicit and blocks resume before the frontend builder.

For a stopped target at its recorded source:

    bash scripts/devcontainer/lifecycle.sh start kaori-dev-fresh-01
    # Native status and unseal with retained original shares if sealed.
    bash scripts/devcontainer/lifecycle.sh resume kaori-dev-fresh-01

No native init or fresh role/schema provisioning occurs. Resume and foreground
web require the exact canonical registration to verify through the private
native OpenBao Proxy. Historical JWT/AppRole registration results and residual
registration-workload receipts (including dangling symbolic links) block
admission; do not delete or rewrite receipts to bypass the check. Foreground
web holds a shared target lock after native admission; only doctor may acquire
a concurrent shared lock, under the global lifecycle exclusion. All other
lifecycle operations require exclusive target access. Normal resume never uses a root
token. Native registration recovery and renewable identity qualification remain
separate work under #5959 and #5968; report consumer credentials and external
provider AppRole are outside this retirement scope.

## Upgrade and checkpoint

Drain queues, stop the web process, disconnect other editors/external writers,
fetch the reviewed descendant commit, and retain the currently installed clean
detached worktree until the command has stopped writers and taken its checkpoint.
The command switches only this isolated detached checkout to the explicit SHA.
The operator owns exclusive local Docker access for the whole lifecycle.

    bash scripts/devcontainer/lifecycle.sh upgrade kaori-dev-fresh-01 "$TARGET_SHA"

The command stops Beat, workers, workspace and OpenBao, checks for remaining
sessions, captures paired PostgreSQL archives and private recovery evidence,
then switches to the reviewed descendant, builds the candidate migrator,
and invokes the existing db-bootstrap --upgrade-only path. No fresh admin.
The workspace is recreated; resume rebuilds/recreates workers after provider
qualification. An incomplete upgrade marker blocks normal start/resume.
The provider version remains pinned; provider/schema upgrades, dependency
compatibility and image transition require separate admission. If migration
fails, preserve the checkpoint and stopped state; do not downgrade in place.

For an independent checkpoint at the current installed source:

    bash scripts/devcontainer/lifecycle.sh backup kaori-dev-fresh-01

The target remains quiesced. Checkpoint includes app database, encrypted
OpenBao storage rows, local instance volume, protected application ENV and
source/provider identity, with checksums and private file modes. It is NOT
encrypted offsite backup. Never upload it to Git or share its contents.
Use approved separate custody for original Shamir shares, recovery/root
authority, audit trail, external S3 artifacts/configuration, and nonlocal
runtime/deployment secrets. Native TLS leaf material is regenerated only for
the independent recovery target. No Redis/broker replay; outstanding jobs
must be reconciled explicitly. Local instance archive excludes Beat state
on restore; custom local paths outside the instance volume need independent
backup. Retention and offsite backup are separate operations.

## Recovery rehearsal

Use a trusted private checkpoint with exact recorded source and provider
image. Stop ALL source project containers before recovery; never run cloned
provider identities in parallel. Make a new Linux checkout of the recorded
source SHA, not the source target's local ENV/secrets. Use a unique target
name and alternate port.

    bash scripts/devcontainer/lifecycle.sh prepare-recovery kaori-dev-fresh-02 5501
    bash scripts/devcontainer/lifecycle.sh restore kaori-dev-fresh-02 /absolute/private/checkpoint

Prepare creates new independent PostgreSQL roles/TLS and empty storage,
including a project/logical-volume-labeled empty instance volume,
but does not start OpenBao, app schema bootstrap or workers. Restore checks
fixed filenames and checksum manifest, source/provider identity, stopped
source, empty destination databases and local instance volume. It restores
the app archive with migrator ownership, encrypted OpenBao records with
dedicated ownership, existing application encryption/session keys and local
instance artifacts. It reapplies canonical runtime grants and verifies the
same schema head; no migration, fresh admin creation or destructive clean.
The two DB restores are independent transactions; partial failure requires
inspection and a new isolated target, not repeat against populated state.

Use original Shamir shares to unseal recovered OpenBao; NEVER initialize a
new cluster. Verify recorded native UUID via resume before worker activation.
Review the retained private application ENV and provision the approved
non-DB configuration/credentials and external artifacts independently before
resume. Original administrator/password remains authoritative; the new
generated ADMIN_PASSWORD is not the restored login. A duplicate provider UUID
must not be active alongside the original. Installed/recovery lifecycle actions
use a host-local lock and check known same-UUID target receipts in both
directions. This does not fence older scripts, raw Docker commands, or remote
hosts; operator exclusion remains mandatory. Check external access and
reconcile jobs before starting workers.

## Consolidated review checklist

| Gate | Fresh | Existing | Upgrade | Recovery |
| --- | --- | --- | --- | --- |
| Target/volume isolation | New | Same | Same | New |
| App schema and role ACL | Bootstrap | Verify | Migrator | Restore/verify |
| OpenBao TLS/schema | Prepare/verify | Verify | Verify | Prepare/verify |
| Native cluster UUID | New | Same | Same | Same as checkpoint |
| App admin | New | Preserved | Preserved | Preserved |
| KV and inventory evidence | Publish | Compare | Compare | Compare |
| AppRole access and audit | Verify | Verify | Verify | Verify |
| Report generation/download, Verify Storage, Archive | UAT | UAT | UAT | UAT |
| External storage, encryption custody, queued job reconciliation | Review | Review | Review | Review |

Before release: exercise negative TLS, sealed/unavailable state, partial
failure, checksum/target mismatch, expired credentials, root retirement,
audit delivery and restore of external storage. The current local adapter
does not integrate OpenBao into server deploy.sh/backup.sh/restore.sh yet;
existing server app-only deployment/rollback remains authoritative and must
not be misrepresented as paired OpenBao recovery. Official CI/security,
hosted staging, immutable release and production admission remain pending.


## Consolidated acceptance and cleanup

Human local UAT at a5bac0bb: fresh bootstrap/login/rendering (manual repair),
existing restart/unseal and registration, upgrade schema/ACL, paired checkpoint
and independent recovery with original login, dashboard, light/dark, OpenBao
connection, activity history and Jobs UI accepted. Registration rotation on
fresh-02 preserved canonical integration ID 1; old SecretID retirement request
accepted, independent native retirement evidence remains separate. At 45cd61a,
guarded web admission, consolidated UI regression and virgin fresh-03 initial
password replacement (all nine operator checklist items) accepted. Vendor
reconciliation #5588/#5590 verified four pinned assets and one font; disposable
vendor checkout removed after ancestry verification. Actual queue execution,
Report/Archive external storage, native negative paths, new recovery volume
behavior and official executable checks remain separate gates. See issue
#5577, #5576, #5581, #5586 and #5588 for operator evidence.

Inventory disposable containers, ignored local build output and historical
work branches by exact project/commit; no global Docker prune or Git clean.
Retain canonical tests, lifecycle scripts, protected checkpoints, original
Shamir custody, audit evidence and the accepted recovery target. Retire test
credentials and remove only explicitly approved disposable environments after
final acceptance. Do not relabel or recreate accepted existing volumes merely
to silence the historical Compose warning. The committed vendor snapshot was reconciled in #5590. Return normal local
work to the canonical kaori-dev checkout on kaori/review/staging-uat; do not
copy fresh-target .env, database, provider identity or Shamir material into
it. Stop and inventory the exact disposable fresh projects first, retain
protected checkpoints and audit custody, verify primary workspace before
explicit removal of temporary resources. Qualify Report/Archive against the
primary environment's independently approved storage profile (#5532), not
new real credentials copied into disposable targets. Official CI and branch
hygiene dispatch remain on explicit maintainer hold.

## Native-first target boundary (#5629)

The explicit `fresh-native` candidate uses the same isolated target adapter for `bootstrap`, `start`, `resume` and `web`. Do not apply the historical ENV checkpoint/restore or upgrade procedure to it: those actions are blocked for native targets until paired native recovery and upgrade are independently admitted. Use [FRESH_INSTALL.md](FRESH_INSTALL.md) for the candidate sequence. The original `fresh` mode retains its existing paired lifecycle contract and is not native-first.

### Guided local lifecycle (#5636)

For an installed native CLI target, stop the foreground web with Ctrl+C, drain jobs and exclude other writers, then use `./kaori stop --project NAME`, `./kaori start --project NAME` or `./kaori restart --project NAME`. Stop retains containers, volumes, protected files and independent recovery custody; no reset, removal, migration or initialization. Start uses original recovery shares if the existing Vault server is sealed. The per-target lock remains held during foreground web; another target may perform independent lifecycle work after web admission releases the host-wide lock. Do not use a raw Docker operation to bypass target fencing. Actual restart, worker and login UAT remain required.

### Native paired checkpoint candidate (#5640)

The isolated native engineering action reuses the existing paired PostgreSQL and
instance archive path:

    bash scripts/devcontainer/lifecycle.sh native-checkpoint PROJECT

Use only a completed native target at its exact clean installed source. Stop
foreground web with Ctrl+C, drain queues, exclude external writers and confirm
private custody. The action requires the exact registered cluster, current
schema/runtime ACL and all four qualified protected startup envelopes. Beat,
workers, workspace and OpenBao are stopped; remaining database sessions block
capture. PostgreSQL and Redis remain running; the target is quiesced, not serving.
On failure, preserve the target and any incomplete checkpoint. Never reset or
automatically restart; inspect before using the existing start/unseal/resume path.

The native-v1 manifest covers application database, encrypted OpenBao storage,
local instance archive, exact source/project/provider/cluster receipts, the
four startup version references and validated loopback port. It does not copy
arbitrary application ENV, raw startup envelopes, infrastructure role passwords,
root tokens or Shamir shares. Retired application secret assignments are rejected.
The native checkpoint compare job requires native Proxy registration and reads
the exact pinned startup KV versions through the independently scoped checkpoint
Proxy. Historical JWT/AppRole comparison is not a supported fallback. Local
delivery versions alone are not proof of live native KV readback. Actual
checkpoint and independent restore qualification remain required. Additional
non-secret configuration, original Shamir custody, independent audit evidence,
infrastructure roots and external artifacts must be preserved separately.
No Redis/broker replay. The checkpoint contains sensitive data, is owner-only
(0700 directory, 0600 files) and is not an encrypted offsite backup. A successful
checksum readback precedes atomic publication of latest-checkpoint.

Capture alone is not proof of recoverability: native independent restore,
credential re-delivery, database role reconciliation and upgrade remain blocked
until qualified; historical ENV restore is retired. The `kaori backup` CLI
delegates to the native checkpoint candidate. Never use a candidate checkout
to change a previously pinned installed source.


### Native independent data restore candidate (#5640)

The engineering-only recovery preparation uses a new checkout of the exact
checkpoint source and a distinct project and loopback port. Stop every
source container first; retain the original target and recovery shares.

    bash scripts/devcontainer/lifecycle.sh prepare-native-recovery NEW_PROJECT NEW_PORT /absolute/private/checkpoint
    bash scripts/devcontainer/lifecycle.sh native-restore-data NEW_PROJECT /absolute/private/checkpoint

Preparation creates independent PostgreSQL roots, TLS and empty storage,
with native configuration and an empty protected startup directory. No
legacy application credentials are generated. The restore validates the
fixed private native-v1 manifest and exact checksums, source, provider
image, project, distinct port, cluster and four version references before
database mutation. It reuses the existing empty-target checks, archive
validation, database restore and grants. A pending marker and peer identity
are recorded before mutation; partial failures are not retried. No app,
workers or OpenBao are started, no installed-source receipt is published.
The source must stay stopped while the recovery target is active. This
stage does not establish recoverability: original-share unseal, exact KV
re-delivery, restricted database role reconciliation and registration
verification must be implemented and locally qualified before activation.
Do not use retired ENV restore or the fresh installer to complete it.
CI and promotion remain HOLD.


### Native material re-delivery candidate (#5640)

After verified native data restore, keep the original source fully stopped
and use a private terminal:

    bash scripts/devcontainer/lifecycle.sh native-recover-material NEW_PROJECT

This starts only restored OpenBao and guides unseal with the original shares.
It never initializes the restored storage. The exact restored cluster UUID
and local peer exclusion are required before secret retrieval. A dedicated
one-shot recovery service verifies existing exact-path read policies, uses
short-lived nonrenewable read-only tokens, reads the checkpoint's four current
KV versions with metadata and cluster checks, revokes the tokens and writes
only qualified owner-private 0600 envelopes into the target startup directory.
No startup KV values are generated, republished or copied to ENV. The recovery
service does not mount the independently generated bootstrap DB input.
A failed or partial material-delivery attempt is retained; do not delete
receipts or retry against partial delivery. The application and workers
remain stopped. DB role reconciliation, actual native version selector
application, registration and application admission still require separate
implementation and local UAT. The temporary read-token lifecycle is the only
provider write in this delivery step; original root/share custody stays
independent. No CI or production deployment.


### Recovery role reconciliation and admission (#5640)

After native material delivery, use the private local recovery terminal:

    bash scripts/devcontainer/lifecycle.sh native-admit-recovery NEW_PROJECT

The isolated one-shot role job receives only the restored PostgreSQL envelope
and the target bootstrap administrator input, not the migrator or other
startup scopes. It requires the canonical local runtime DSN, verifies TLS
using the target CA, verifies the restricted role, reconciles only its
password using a SCRAM verifier and proves actual restricted login. The
original database admin/migrator roots remain independent. The generated
runtime password in the target bootstrap ENV is the virgin initdb seed,
not the recovered runtime authority; do not use it to reinitialize or rotate
the populated database. No recovered credential is written into ENV.

Only exact numeric startup selectors are applied to the private application
configuration. Workspace starts only after role reconciliation; canonical
schema/runtime ACL, registration and peer checks precede the final installed
receipt. Pending recovery blocks normal lifecycle on any partial failure.
No new administrator, migration, provider initialization or worker start.
After successful admission use the ordinary native start/resume lifecycle
and verify original login, actual worker replies, Beat execution and browser
acceptance. Additional non-secret configuration and external integrations
require independent review before activation. This candidate is not actual
local UAT or production admission. CI remains HOLD.


### Canonical local CLI integration

Use `./kaori backup` and `./kaori restore --project NEW_PROJECT --port NEW_PORT
--checkpoint /absolute/private/checkpoint` from the exact respective
source and recovery checkouts. The CLI delegates to the existing guarded
lifecycle; it is not another mutation engine. Preparation validates the
checkpoint before allocating a new target and restore revalidates it
before database writes. Backup leaves DB/Redis running, so fully stop the
source before activating the recovery peer. The successful restore
handoff is admitted application configuration with workers/web stopped,
not human recovery acceptance. No automatic retry of partially mutated
targets. Native upgrade remains separately held. See FRESH_INSTALL.md
for the supported local candidate workflow and remaining UAT.


### Native upgrade and independent rollback candidate

The canonical upgrade command supports only a reviewed descendant of the
installed source with unchanged deployment/startup authority and existing
migration history. Both backup and upgrade now compare four local startup
envelopes with current exact provider KV values before capture, via a
read-only mount and scoped short-lived tokens. Token issuance/revocation
is the only provider write in the comparison job. Keep the external
writer exclusion in force until the paired checkpoint is complete.

Native upgrade retains the original SHA and checkpoint before switching
source. After migration and application checks it starts the same pinned
provider and guides original-share unseal, verifies registration and
publishes the new installed source. Workers require explicit start and
recreation; no claim of actual UI or scheduler acceptance. Failed upgrade
shutdown keeps all receipts and data, and rollback uses the independent
native restore path at the original exact checkpoint SHA. Do not reset
the pending marker, downgrade in place or activate a duplicate UUID.
CI and production remain HOLD.

The candidate migration graph must have one head and contain every recorded
DB head before DDL; Git ancestry alone is insufficient. Original provider
identity is unsealed before migration and verified again afterward. Doctor
also refuses a pending upgrade receipt.

Partial native recovery with a prepared-target receipt can be stopped via
`./kaori stop --project NEW_PROJECT` at its exact prepared source. This
uses target-scoped labels, preserves all receipts and data, and never
replays a failed operation. A missing or ambiguous preparation receipt
requires operator inspection. Normal resume refuses pending recovery or
upgrade before provider interaction.

## Historical registration recovery (pre-release candidate, #5690)

The following records the historical SecretID recovery interface, not a
supported fresh-native recovery procedure. Native certificate replacement
and break-glass recovery require qualification under #5959 and #5968.
Do not invoke the historical command against a fresh native Proxy registration.

If the existing canonical registration SecretID expires, normal setup must
not initialize or re-register the provider. For an isolated Development
target with native provider unsealed, stop foreground web, drain/stop workers,
fence other writers, and use `./kaori registration-recover --project NAME`.
This delegates to the existing guarded local lifecycle. It is not a command
for the primary VS Code DevContainer.

For the exact previously qualified isolated server target, use
`./kaori registration-recover --environment staging --qualification --target NAME --image IMAGE@sha256:DIGEST --source SHA --release VERSION`.
Application services must be stopped, external writers fenced, and original
independent recovery custody available. The native lifecycle lock, source
and container identity, provider UUID, role and policy comparisons and
verified encrypted DB replacement remain in force. On successful recovery
the target is stopped; use existing start explicitly. If any step fails,
preserve state and reconcile before retry. Root is prompted transiently in
the operator job, never stored or used for unattended rotation. No automatic
retry, active release promotion, optional S3 activation or re-initialization.

Doctor must separate registration authentication and core service readiness
from credential lifetime. NOT_ADMITTED is not a successful lifetime gate.
Doctor now delegates to the existing private Proxy registration verifier,
rejects pending lifecycle transactions and pre-existing operator services,
and checks worker replies, Beat container and HTTP readiness under guarded
lifecycle locks. Actual concurrent web/doctor and Proxy cleanup qualification
remain required. Exact-candidate executable validation and local UAT
remain required before official admission, which remains HOLD.

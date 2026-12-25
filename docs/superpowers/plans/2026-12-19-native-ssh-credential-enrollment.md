# Native SSH credential enrollment implementation plan

Reviewed design: [native SSH credential enrollment](../specs/2026-12-19-native-ssh-credential-enrollment.md).

1. Add deployment-only core and isolated unit cases. Reuse native cluster, audit, policy, and KV transport helpers. Split the exact writer and verifier policies and require current caller authority before opening credential custody and before writing. Confirm stable version 1 readback and retire both tokens before returning a non-authorizing receipt.
2. Verify with a disposable TLS OpenBao and synthetic credentials: create once, readback, metadata-only isolation, denied alternate paths, and no writes on conflicts. Do not contact X300 OpenBao.
3. Wire a deployment-owned launcher under the existing installer lock and reviewed authority. Keep token issue/custody and local input outside ordinary web/workers. Use the existing metadata collection and scope grant flow; verify the resulting references via UI separately.
4. Keep live identity provisioning, actual local credential import, independent SSH trust, VM access, and Apply outside isolated test authority.

## Isolated checkpoint

The deployment-only core is implemented, but no native installer command,
web endpoint, worker task, real credential import, or preflight is enabled.
The synthetic native harness runs on a disposable internal Docker network,
starts its own OpenBao 2.7.3 with TLS and declarative audit, and publishes no
host ports. It verifies exact version 1, no repeat write, exact-path access,
token retirement, and metadata-only denial of credential reads.

Run with the existing local test runner image:

```sh
KAORI_QA_WORKSPACE_IMAGE=<local-workspace-test-image> \
  bash scripts/native_ssh_enrollment_smoke.sh
```

Local verification: 52 focused tests passed across enrollment, inventory
publisher, native credential reader and metadata collector; native smoke,
Ruff and shell syntax passed. Next: installer-owned invocation, lock and
approval evidence, metadata collection and independent UI scope review.

## Installer wiring checkpoint

The native UAT CLI now invokes the signed intake through the existing
lifecycle lock and a dedicated read-only Compose job. A pending marker fences
uncertain outcomes. Qualification uses synthetic signed intake and transient
tokens on a disposable OpenBao only. The independent custody producer and
metadata collection/UI scope remain follow-on integration; no actual
credential was used. See [the installer contract](../../../deploy/server/secret-store/SSH_ENROLLMENT.md).

## X300 handoff: installed source differs from the isolated recovery candidate

The X300 trial records install source `9bf54f6c07dcd00d5dc3c591569ce36a6e74971b`.
The isolated working installer candidate is
`f3a438ac6634afe56fda803fa2c52a2e65c34b04`. Git ancestry and unchanged
Alembic files are not enough: the existing source-only guard correctly refuses
this pair. The candidate changes deployment tooling and the PostgreSQL runtime
grant contract; it is not an ordinary editor refresh or a supported app-only
upgrade. Do not add a portable anchor, rewrite the installed source receipt,
or reuse inventory-publisher approval to force admission.

The PostgreSQL grant delta from `dabe9a543` makes audit batches and consent
records append-only for the runtime role. A fresh network-disabled PostgreSQL
fixture, with synthetic records and no real volumes, showed the base grant
allowed UPDATE/DELETE; the candidate allowed SELECT/INSERT only on both
tables. The original test rows and migration marker remained unchanged.
This establishes the required authorization difference; it does not establish
the state of the active X300 PostgreSQL.

Continue by qualifying the exact deployment transition on disposable state,
including read-only checks for the expected schema, effective grants, and
preserved inventory/parser evidence. Separate admission is required for any
live transition or privilege refresh. Only after installer admission and
independent approval of the actual record may a custodian enroll the real key.
No VM access, host binding, or execution admission is implied by either step.

### Database-only qualification

`scripts/devcontainer/verify_postgres_runtime_grants.sql` verifies the exact
reviewed Alembic head and effective privileges as the real runtime role, in a
read-only transaction. It does not change grants or check runtime receipts.
The disconnected rehearsal is reproducible with the cached local PostgreSQL
image ID. It mounts no installed directories or volumes:

```sh
KAORI_QA_POSTGRES_IMAGE=<verified-local-image-id> \
KAORI_QA_BASE_SOURCE=9bf54f6c07dcd00d5dc3c591569ce36a6e74971b \
  bash scripts/devcontainer/runtime-grants-qualification-smoke.sh
```

A baseline grant, incorrect schema head, wrong login and inherited column
UPDATE must all fail. The reviewed grant must pass without changing any row
or migration marker. No production or installed database has been checked.

The rehearsal also preserves the exact synthetic PostgreSQL receipt and
associated terminal parser job across the grants change. A read-only query
as runtime requires KV version 1, a matching fingerprint, parser verified,
a successful canonical parser job, and execution still denied. Changing the
synthetic job to claim execution causes the comparison to fail. Separately,
49 receipt and parser tests pass. This checks preservation and interpretation
of stored evidence, not the active UI, OpenBao content, or a deployed upgrade.

The database rehearsal restores the synthetic baseline with pg_dump into a
second network-disabled, disposable PostgreSQL server. The restored database
must reproduce the original ACL refusal and exact receipt before the candidate
grant is applied. Afterward it must pass the grants verifier with the same
Alembic marker, audit rows and inventory/parser evidence. The source fixture
keeps the original grants and rows throughout. This is evidence for the
PostgreSQL restore step only: it does not qualify a coordinated checkpoint of
PostgreSQL, OpenBao and installer state, nor does it admit an X300 upgrade.

### Review record: X300 deployment transition is on HOLD

| Check | Result |
| --- | --- |
| Installed trial source | `9bf54f6c07dcd00d5dc3c591569ce36a6e74971b` |
| Candidate exercised in this review | `2a57644485b1385cca62f0ac5fac690c38454922` |
| Git and migration files | Candidate descends from the installed source; no files under `migrations/` changed. The installed migration head was not queried. |
| Portable source guard | Same-source control accepted; candidate refused. |
| Installer and runtime-grant contracts | 216 tests passed on the exact candidate. No live installer command ran. |
| PostgreSQL fixture | Restored baseline preserves grants and evidence; candidate grants verify after restore. |
| Full deployment transition | Not qualified. Dockerfile, native recovery wiring and PostgreSQL grant inputs changed. The documented app-only upgrade does not cover this change. |

The next review is to admit a **deployment-transition design for the existing
installation**, not to rerun inventory review, reinstall X300, or authorize SSH
use. Preserve the installed source and backup receipts as evidence. The
separate design must identify the exact source pair and immutable images,
prove a paired recovery of PostgreSQL, OpenBao and installer state on a
disposable target, and show that a failed worker/issuer or grants check
cannot admit services. After restore or transition, check schema and effective
runtime rights, inventory receipt and parser job continuity, unchanged
provider identity, and that no plan or execution is authorized. Specify which
evidence establishes the rollback point before proposing any live change.

Do not add a portable-source exception, rewrite the installed receipt, or
use the app-only upgrade to apply this deployment change. After both
qualification and separate approval of a live transition, the actual SSH
enrollment still requires independent custody approval. No VM power-on,
network preflight, or Apply is part of this review.

### Native paired payload rehearsal

Run the existing lifecycle's checkpoint, exact-source manifest validation, and
payload-restore functions against fresh, synthetic fixtures:

    KAORI_QA_POSTGRES_IMAGE=<verified-local-PostgreSQL-image-id> \
    KAORI_QA_WORKSPACE_IMAGE=<cached-KAORI-development-image> \
      bash scripts/devcontainer/native-paired-checkpoint-smoke.sh

The harness uses a private internal network, two PostgreSQL fixtures, two TLS
OpenBao processes, and temporary instance volumes; it publishes no ports and
uses only locally cached images. Docker targeting and preconditions are test
adapters, not a replacement for lifecycle dispatch. The restored provider must
start initialized and sealed, retain the same cluster ID, and return KV version
1 matching the application receipt. A newer source-only version must be
absent. The runtime grant check, installer pending receipts, and persistent
instance artifact must survive; transient Beat state must not. Damaged
payloads, a different source, and replay into populated storage are refused.

The official startup provisioner also initializes all five protected values
and the native checkpoint certificate role before capture. After recovery,
the real certificate Proxy and exact-version comparison match all five
restored values against the independent, read-only synthetic startup copies.
The same comparison rejects a different cluster ID and a changed local
value at the same version. Against this minimal schema, the real workspace
admission check must read the protected database connection and refuse
admission, leaving the restore pending. The published dedicated worker has
no Alembic migration graph; the migration check belongs to the lifecycle
before worker start, not a forced worker-only WAIT_FOR_SCHEMA mode.

The default mode qualifies logical payload and certificate Proxy continuity plus
negative workspace admission. It does not qualify recovery of live startup
material, successful workspace or worker start, or a deployment transition.
A disposable target with the complete reviewed schema and actual startup
admission checks is required for positive worker readiness. The existing
X300 deployment hold remains in force.

### Full-schema recovery and worker readiness fixture

The same rehearsal accepts `--full-schema` and a locally cached
`KAORI_QA_WORKER_IMAGE=ghcr.io/oxy7o/kaori-automation-worker@sha256:<digest>`.
It applies KAORI's actual migration graph and runtime grants and uses the
application CLI to seed a first administrator with synthetic credentials.
The fixture creates only an inactive provider reference for paired capture;
it neither establishes normal provider registration nor grants execution.
The database uses local fixture authentication on the private Docker
network; this is not production database transport or authentication proof.

On the restored target, the workspace gate requires the current migration
head and restricted role before any worker launch. The application readiness
endpoint and a single Celery ping addressed specifically to the published
worker are the positive checks. The worker uses a disposable, empty,
password-protected Redis broker with automation execution disabled. The
synthetic pending marker is not replaced with an installation or upgrade
receipt. No hosts are contacted and no playbook is started.

Local positive readback: the actual migration head and runtime ACL check
passed after restore; `/health/ready` returned HTTP 200, and worker digest
`sha256:0946a3ed2319fbe4b441266e9cf076c62c0cb3d577df211d9d5e1af05ea7f1ea`
returned a targeted Celery pong. All 51 focused startup and checkpoint tests
passed. This does not change the separate admission requirement for a live
X300 installer transition.

### X300 maintenance decision: no verified rollback point yet

Read-only X300 review found the trial still records installed source
`9bf54f6c07dcd00d5dc3c591569ce36a6e74971b`. Candidate
`68d1f61d88ae46b72729caf1cca4efa9ef1c9784` passed disposable full-schema restore,
but still fails the portable source guard. No migration files changed; the
runtime grants, Dockerfile and startup/deployment wiring do. No checkpoint
pointer existed at review time. No live backup, downtime or provider action
was attempted.

**Do not run backup or upgrade yet.** The trial has an active
`native-inventory-publisher` with the trial's own project label. The recorded
source's normal writer stop list does not include that separately attached
service. Its quiescence check correctly rejects the publisher or any
remaining application database session. Running backup blindly can stop the
ordinary application services and then fail before producing a checkpoint.
Synthetic rollback evidence must not be substituted for a real checkpoint.

1. Review the exact-source maintenance plan that drains work, closes web,
   excludes the publisher and other writers, and records how each service
   is returned if capture fails. Use only a reviewed, target-scoped shutdown
   under installer coordination; do not add an allowlist exception, rename
   service labels, or copy live data out of the installer path.
2. With separately approved downtime, capture the paired checkpoint at the
   recorded source, verify the manifest and retain the original installation.
   Qualify independent restore at that exact checkpoint source on a separate
   target before authorizing changes to the source. Keep same-identity peers
   mutually exclusive. Keep recovery custody out of chat and logs.
3. Only then review and authorize the deployment transition as its own
   operation. If transition checks fail, keep the failed target fenced and
   restore independently from the pre-change checkpoint, not by restarting
   older binaries against changed storage. Until separately admitted, retain
   the existing app-only guard and do not enroll SSH or run Kubespray.

A next approval can cover only reversible checkpoint maintenance once the
publisher shutdown/resume sequence is reviewed. It does not cover upgrade,
SSH enrollment, or Apply.

### Publisher stop/resume rehearsal

The candidate refuses to stop core services when the separately admitted
publisher is running, or its exact project/service status cannot be read.
It still rechecks quiescence and residual database sessions before capture.
The opt-in publisher is not stopped or reactivated by the base installer:
its admission and private material remain separate.

On SIGTERM the candidate publisher stops taking new requests, allows the
current request to finish, and unlinks only its own socket. The listener
reopened the same path on restart, both after an idle shutdown and after
an in-flight synthetic response. The test ran in a network-disabled
container with database and OpenBao adapters stubbed, so it does not prove
real in-flight publication recovery or a bounded stop for stalled jobs.
Forced stops and preexisting sockets remain inspection cases; never delete
a socket or replay a publication blindly.

The live trial still uses its earlier installed source. This patch is not
an exact-source backup authorization or a qualified overlay activation for
that installation. Before checkpoint maintenance, reconcile how that
specific publisher can be drained, stopped and verified without losing its
separately governed resume authority.

### Compatibility with the publisher currently installed on X300

Read-only inspection matched the listener baked in the running publisher
image `sha256:e261ab265cc77988312a25a50fce164385e7f54b46f1adcbd2accd06bd74ad38`
to the recorded install source. Its listener SHA-256 is
`690f121bdb06765601d73ed42bbff945b1197ed0860d0a7635aae5299fdb0a37`;
the candidate listener is different. No source bind overlays the listener
in the running container. A restart of that image cannot install the fix.
Installing the candidate requires an immutable publisher image, separate
overlay admission, and the governed source transition; do not substitute
a bind mount, hot-copy, or source marker change for admission.

A scratch container using that exact cached image ran the candidate
listener's signal/cleanup tests with the candidate file mounted only for
the test. It had no network and no authority, database, OpenBao or
production volume mounts. The same-directory restart preserves the
synthetic `.attempted` marker and rejects reserving the operation again.
That is evidence of runtime compatibility, not a tested replacement image
or a live rollback checkpoint.

The paired checkpoint captures PostgreSQL, OpenBao and the instance
volume. Publisher attempt markers live in its separately mounted socket
directory, not the instance volume. A full publisher rollback plan must
preserve and independently qualify those markers or keep the publisher
disabled; do not reopen uncertain or unconsumed approvals by treating an
empty marker directory as recovery. Do not copy the private key or
credential envelope into a general checkpoint.

### Rollback defaults to core KAORI only

The candidate evaluates the recorded recovery source before `start`,
`resume`, and web/editor entry. It refuses to start core services if the
old source is still running, its container state cannot be verified, or
the recovery target already has an active inventory publisher. Ordinary
Compose does not load the optional publisher overlay. This deliberately
does not restore publisher custody or acknowledge its attempt markers.

Consequently the default recovery plan can return core KAORI without
reopening old publication jobs. Publisher reactivation is a separate
decision: first reconcile committed inventory, audit/approval state, and
retained attempt markers. Uncertain attempts stay closed to replay.
Ordinary checkpoint validation and the existing execution HOLD are
unchanged. These are local code/contract results, not permission to run
maintenance or change the active X300 installation.

### Reconciliation of an existing portable SSH signer assignment

If the original registered role signers are still present but their public
assignment belongs to a previous native OpenBao cluster, do not commission
new role keys. A separately authorized operator may use
`python3 scripts/devcontainer/portable_ssh_commission.py --project <existing-project> --rebind-existing`.
The old assignment and both role pins must verify against the current
independently mounted deployment root and the same portable target. Only the
cluster binding changes; original signer identities, public pins and expiry
remain unchanged. The old signed manifest is archived by its digest; conflicting
already-installed public evidence is refused rather than overwritten. The
existing root signs only the new public assignment. This operation does not
approve a credential, import a private key, contact SSH hosts, or authorize
execution. A current maker/checker UI SSH import approval and the normal
independently signed credential handoff remain mandatory.

### Critical path from the accepted inventory to host preflight

Do not reset X300 or repeat inventory Publish and Ansible parser merely to
move to the next gate. Preserve their version-1 inventory and parser
receipt. They qualify the inventory only, not host identity or execution.

| Step | Acceptance and boundary |
| --- | --- |
| Admit the installer revision on the existing trial | Exact installed/reviewed source pair, verified checkpoint and publisher drain, then a separately admitted deployment transition. The app-only guard correctly refuses this pair. No maintenance has run. |
| Enroll and collect the one SSH record | Exact target and recovery receipt, two independent custodian/reviewer statements, scoped OpenBao enrollment, and metadata-only exact-version readback. Existing collector `collect-enrolled-openbao-ssh` must not be treated as ordinary operator setup or require a separate token from the UI user. |
| Bind access and trust for the three registered hosts | Verify the host-key provenance, endpoint/revision, credential reference and scope. Do not replace authorization with a successful parser result. |
| Read-only host preflight | Only after the prior gates and separate scoped authority. This is when the three VMs become necessary. Facts and Plan review do not authorize Apply. |

Review evidence at `555b690eb`: the disconnected regression for inventory
parser, SSH admission, host binding and static/committed preflight passed
243 tests; 10 PostgreSQL-only cases were initially skipped. A second run
on a private disposable PostgreSQL fixture passed all 63 binding tests,
including those 10. No real SSH material, host probe or execution occurred.

### Immutable local publisher build for deployment review

* Source: `34d81cbb7b02b77a13749132137ef9d57a265746`.
* Official Dockerfile target: `development-inventory-publisher`; build
  context was the committed Git archive, not the installed worktree.
* Local tag: `kaori-inventory-publisher:x300-review-34d81cbb7b02`.
* Immutable local image ID (also read back from a disposable container):
  `sha256:325b8d1f3b680b49b6c5747e3a2698906914720b0e392c7bde230f1743210247`.
* In an isolated network-disabled test of the built image, the listener
  matched the source checksum with no code overlay and refused startup
  without deployment authority. Twelve listener tests passed (two
  source-layout overlay tests were outside this image-only run).

The running X300 publisher still uses its old image; nothing was retagged,
published or switched. This is an immutable local artifact for reviewing
the transition, not a GHCR release, signed enrollment packet, or permission
to deploy. A separately reviewed backup/rollback path and overlay admission
are still required before use with the real database or provider.

### Rollback baseline at the recorded X300 source

`KAORI_QA_INSTALLED_SOURCE` selects the Git revision of the installer
payload functions and grants in the disposable full-schema rehearsal.
It accepts an ancestor only, and rejects changes to the migration graph or
startup provisioner relative to the review checkout. It never uses data,
runtime state or source markers from the installed X300 trial. The
read-only live inspection confirmed the trial's tracked checkout still
matches the installed source; its untracked parser projection was not
changed or moved.

The historical checkpoint must refuse the actual review SHA as a direct
restore target. A rollback at the exact historical SHA must preserve the
provider identity, inventory reference, and original ACLs, rather than
silently applying the candidate grants. This distinguishes a tested
rollback baseline from the still-unqualified deployment transition.
Before live checkpoint capture, the old publisher needs a supervised,
reversible drain/resume path and a downtime decision; no live backup has
been taken.

### Supervised maintenance of the installed publisher

The cached legacy image was tested with the exact listener from the
recorded installed source, without patched application code. In a
network-disabled disposable container, the idle Python process received
SIGINT, exited with 130, removed only its own socket, and restarted twice
with the same state directory and unchanged attempt marker. Database
and OpenBao dependencies were synthetic. This is an idle stop/restart
mechanism, not a signal-based job drain.

The next workstation action, if separately approved, is **checkpoint
capture only for the X300 trial on 5564**. Leave the original DevContainer
on 5443 and the VMs untouched. First verify the exact source, service and
image; exclude new web/worker/other publisher dispatches and positively
confirm no active or uncertain publication. If that cannot be verified,
abort before any stop. Only then stop the reviewed idle publisher and
let the recorded-source installer capture its normal paired checkpoint.
No forced kill, stale-socket deletion, authority change, restaging of
keys, upgrade, SSH enrollment or Apply. If the backup fails, use the
existing verified core start/resume procedure and bring back the unchanged
publisher only after checking socket, admission and attempt continuity.
Unseal may require the existing custodian locally after a provider stop.
Do not collect shares or upload the checkpoint.

### Trial 5564 checkpoint and next transition gate

This updates the pre-capture status above. The installed-source installer
captured the paired checkpoint at
`9bf54f6c07dcd00d5dc3c591569ce36a6e74971b`; all ten manifest checksums
matched. The same installation resumed with OpenBao unsealed, queue workers
and scheduler running, and HTTPS readiness returning 200 with certificate
verification. The existing publisher container resumed and its listener
was verified without a Publish request. Its attempt-marker metadata
remained unchanged. The separate 5443 installation was not changed.

The comparison against local review source
`092acc14f2800f584034c0999c4c3a768ffd682a` found no migration changes,
but found changes to the Dockerfile, runtime grant SQL and installer
wiring. An ordinary app-only upgrade remains out of scope: unchanged schema
does not imply unchanged deployment authority.

PostgreSQL qualification used the installed PostgreSQL image with synthetic
data, no network, and no trial volumes. A separate restore preserved the
baseline ACLs. Candidate grants then passed, retaining both the inventory
receipt and matching terminal parser result. Wrong login, wrong migration
head, inherited column mutation, and a receipt claiming execution authority
were rejected. This qualifies the database grant component only.

Still required before any trial switch: qualify the supported transition
on one isolated provider identity, matching exact workspace and publisher
images, protected startup material, readback, receipt continuity, and
exact-source rollback. The real checkpoint has been hash-verified, not
restored. Do not substitute a permissive source anchor, replay Publish, or
use SSH/Apply as transition checks.

### Dedicated local deployment transition: implementation boundary

Keep ordinary upgrade, portable refresh, and exact-source restore unchanged.
Use a separate lifecycle entry point, not a portable anchor or a switch in
the normal upgrade command. Reuse lifecycle locking, native registration,
startup readback, and rollback rather than implementing a second installer.

1. **Read-only admission check.** Bind the trial project, installed/reviewed
   Git revisions, provider identity, checkpoint manifest hash, and exact
   installed/candidate workspace, worker and publisher images to one
   reviewed transition. Compare actual selected Compose services and
   effective grants. Reject absent/expired authority, mismatched images or
   checkpoint, or any provider/volume/network topology changes. Commit no
   live target receipt in this step.
2. **Isolated transition rehearsal.** Run the transition on disposable
   PostgreSQL/OpenBao fixtures with the same provider identity across the
   switch. Once writers are quiescent, retain the paired checkpoint and
   lock before changing grants or images. Require both positive and
   forced-failure cases: the positive case preserves inventory/parser
   receipts and passes the real startup gates with execution disabled;
   the failure case keeps the source receipt unpublished and restores the
   old source into a separate virgin fixture, with the new instance off.
   The publisher stays off on rollback until attempt evidence is reconciled.
3. **Separate 5564 maintenance decision.** Only after the exact artifacts
   and the rehearsal are verified, request the bounded trial change.
   Neither this plan nor a passed regression is that permission.

Regression baseline: `python3 scripts/devcontainer/native-transition-refusal-smoke.py`
executes the current installer inside a temporary Git checkout and private
synthetic HOME. It proves ordinary upgrade rejects a deployment delta
before Docker, checkout, or recovery receipt changes. Separately, the
full-schema synthetic checkpoint test at `1b5206013` passed same-source
restore, 5/5 native startup equivalence, readiness and a targeted worker
pong. Neither result is yet a live transition or a rollback of trial data.

The read-only checkpoint component is
`scripts/devcontainer/native_transition_evidence.py`. Supply the canonical
operator-owned checkpoint directory, its separately recorded manifest
SHA-256, and exact expected project, source, cluster, port and pinned
provider image. The checker emits only a result, not paths or record values.
It neither validates deployment authority nor replaces the restore guard.
Six synthetic cases passed. On trial 5564 the checkpoint identifiers
also matched the installed source, live OpenBao identity and all ten
checksums. The manifest digest for this observation was calculated locally
from the existing checkpoint, not received as an independent approval pin.
The cached publisher has a prior source label; an exact candidate
workspace/publisher pair and its independent review remain outstanding.

### Common immutable workspace/publisher candidate

- Exact build source: c210d7f78202aa5866dde3ab373de111aa21c621.
- Docker target: development-inventory-publisher from the committed Git archive.
- Local immutable image ID for both service roles: sha256:9dfb0a83510911605d0c58b937117936ab0e95c816ec50ef7f05447f0ba23a5d.
- Local tag: kaori-inventory-publisher:x300-review-c210d7f78202.

The common image is intentional: the admitted workspace and the writer
must refer to the same immutable ID, while the writer never mounts the
editor checkout. Three baked file hashes and the image revision label
matched. The publisher refused startup without its scoped authority;
the isolated test had no network, mounts, or credential material.

The full-schema synthetic checkpoint/restore fixture passed using this
exact image as its workspace runner (with the source mounted read-only
as required by the fixture): native startup 5/5, matching inventory
receipt, exact ACL, readiness HTTP 200, and a targeted pong from the
pinned automation worker. This is not a cross-revision restore test
or a proof of publisher enrollment. Trial workspace and publisher
still use the original image. No artifact was pushed or activated.

### Cross-revision fixture with forced rollback

The full-schema fixture's opt-in `KAORI_QA_TRANSITION_SOURCE` mode
tested installed source `9bf54f6c0` and candidate `c210d7f78` with the
qualified candidate image above. In one isolated source identity, the
candidate grant step and readiness passed without changing schema,
inventory KV version, or the synthetic inventory receipt. Execution
remained disabled. A forced wrong protected startup version was refused
before any admission marker. The source services were stopped and the
original installer payload restored the original checkpoint to a virgin
fixture. Baseline ACL, provider identity, KV v1 and instance data were
preserved; startup verified 5/5, HTTP 200 and a worker pong followed.

The fixture invokes the real SQL, app gates and checkpoint functions.
Its lifecycle adapter is not a deployable transition entry point; the
synthetic receipt is not the live parser receipt and the publisher was
not activated. Trial 5564 continued on its original image. The next
implementation step is the independently authorized, exact-artifact
installer transaction with these acceptance gates, not a live switch.

### Installer read-only transition command

`./kaori native-transition-check --help` describes the exact pins. The
command compares the native target's installed checkout and checkpoint,
running workspace/publisher image identity, running worker and provider
image, and the locally cached candidate image's source label. It does not
stop services, write receipts, select a new image, or grant approval.
Run again under the eventual transaction lock before any mutation; this
non-locking result is a point-in-time observation.

Trial 5564 passed on installed `9bf54f6c0` and candidate `c210d7f78`.
The CLI refused a mismatched candidate source and a mismatched manifest
pin. The manifest used here was computed locally from the observed
checkpoint; independent authorization is still separate. Publisher and
workspace remain unchanged. The mutating installer transaction is not
implemented or admitted by this check.

The transition order is now an internal, non-CLI component in
`native_transition_order.py`. Its backend contract distinguishes fresh
checkpoint capture, durable fencing, verified candidate commit, and
verified virgin-target rollback. The failure paths stop before mutation
when authority or locked readback fails; after an incomplete checkpoint,
uncertain fence, uncertain stop, or ambiguous commit they return HOLD
instead of retrying or overwriting. Eight disconnected tests exercised
the ordering. This module deliberately has no live backend or authority
parser. Wiring those to existing installer primitives and qualifying the
adapter are required before a mutating CLI exists.

The internal approval verifier in `native_transition_approval.py` binds
an operation, local project, provider identity, source and candidate
artifacts, worker/provider digests, and the reviewed checkpoint hash.
It uses the existing Ed25519 verifier, separate custodian and reviewer
pins, purpose-separated signatures, canonical payloads, and a five-minute
authorization window. Seven tests with disposable keys passed; wrong
source artifacts/checkpoint, stale packets, a shared signer and a wrong
signature purpose are refused. The caller must still obtain trusted pins,
consume the operation exactly once under lock, and capture a fresh
drained checkpoint. No signing key or real approval is provisioned here.

The internal transaction now consumes the approved operation under lock,
after recheck and before drain. The private record uses exclusive
creation and file/directory sync; even an incomplete record blocks reuse.
The fixture tested concurrent duplicates, symlinks, nonprivate state,
uncertain sync, and the actual order component calling the file-backed
consumer. Six record tests and nine order tests passed. No record was
created under 5564. The production adapter must still reverify the signed
packet under the real lifecycle lock and keep operation records on the
installer host across recovery; a fresh target is not an excuse to
replay an operation signed for the old target.

The installer gate now uses the real lifecycle lock protocol: acquire
the host-wide lock and then the exclusive target lock, with no creation
or truncation of either file. It rechecks observed pins and expiry while
both are held, and consumes the approved operation before drain. Four
isolated integration tests used real file locks, signed fixture packets
and durable spending: contention, drift, expiry, and a repeated request
never reached service operations. The live 5564 lock-file modes match
the existing protocol; the locks were not acquired on the live target.
The next adapter must supply the genuine Docker/installer observation
and service operations; the test injection is not a user-facing override.

### Fresh checkpoint to lifecycle fence

The installer now has one private primitive for a transition: capture a
new quiesced checkpoint with the existing native function, verify the
published pointer and every payload digest, then write an exclusive,
synced recovery fence. Its caller must hold both lifecycle locks, have
already consumed the exact approved operation, drained all writers and
qualified startup references. Call as a simple command under Bash
errexit, not in a conditional or command substitution. An old checkpoint
cannot substitute for the fresh capture.

The fence records the operation, approval digest, candidate source and
new manifest. It uses the existing pending-upgrade guard so ordinary
resume refuses even from older code, but its structured contents are not
a valid legacy upgrade SHA and convey no authority to recover or switch.
An uncertain write holds, never retries or clears the marker. Isolated
tests verify the checkpoint/fence and exercise native restore; this leaf
does not admit a service driver or change X300. The outer driver must
still qualify and perform exact pinned service recreation, receipt commit
and independently verified recovery under the same locks.

`native-image-switch-smoke.sh` exercised actual Compose recreation from
the old cached image to the exact candidate for both services. It checked
baked source, the idle publisher's socket shutdown, the preserved attempt
marker and reverting the workspace without restarting the publisher.
This is a disposable dev smoke, not the real application start or Publish:
its publisher database and provider are fixture stubs, and 5564 is untouched.

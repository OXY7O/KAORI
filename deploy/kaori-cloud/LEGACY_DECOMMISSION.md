# Legacy Application decommissioning — preflight (#6280)

This first-party inspection increment is independent of the general installer.
The pending #6278 boundary contract and #6026 admission must be reconciled
before staging intake or live replacement. This command cannot delete anything.

## Read-only inventory

Run from an exact reviewed checkout directly on the intended Linux host, not
from a Dev Container, remote Docker context, or CI runner. Use the expected
hostname and Docker daemon ID from trusted operator inventory; do not derive
the expected values from an unverified target. Python 3 and the local Docker
CLI/socket are prerequisites. Do not grant additional Docker access to run it.

```bash
python3 deploy/kaori-cloud/legacy_preflight.py \
  --target kaori-production \
  --host '<expected-hostname>' \
  --daemon-id '<expected-daemon-id>'
```

The command inspects all containers, including stopped ones, and all local
daemon volumes and networks. It checks Compose ownership, expected service
identity, foreign volume/network consumers, overlapping bind mounts and
unexpected legacy attachments. Host paths are inspected only for existence,
symlink and mount boundaries; no directory content or ENV values are read.
The legacy web attachment to edge-public is reported, never disconnected.
Shared resources and all host paths remain untouched. Candidate volume names
are not deletion instructions. The report omits raw inspect data and host
identity; keep it in private operator evidence. Inventory is a point-in-time
snapshot, not an exclusive deployment lock or proof of resource ownership.

Exit 0 means the implemented inventory checks passed; exit 1 means blocked.
Neither result authorizes deletion. Resolve findings by examining live
ownership privately; never loosen checks to fit an unknown resource.

## Dispatch and writer fence

The admitted RC must be available before fencing its publisher. Do not
perform this procedure during #6026 admission or while any other Application
release or maintenance activity is authorized. Coordinate the maintenance
window with the release and host operators. The admitted GHCR workflow
source (reviewed at `d5e0d13`) uses separate concurrency groups; these are
not a host-wide maintenance lock. The auto-staging variable gates automatic
publication/deployment but does not fence manual dispatch or reconciliation.

The authorized repository administrator must set the protected `staging`
Environment variable `KAORI_APP_AUTO_STAGING_ENABLED` explicitly to `false`.
Verify repository and applicable organization values are absent or explicitly
`false` as separate private operator evidence; do not substitute a repository
variable for the Environment value. Then manually disable the following
Application workflows after the immutable replacement
is available and the required release evidence is retained:

| Workflow | Fence rationale |
| --- | --- |
| `publish-staging-image.yml` | RC publisher and automatic deploy dispatch |
| `deploy-staging-host.yml` | Manual and publisher-driven host deployment |
| `reconcile-staging-publication.yml` | Manual and called edge publication |
| `release-image.yml` | Stable release and production authority during maintenance |

Before disabling, reconcile the workflow set against the exact protected
branch sources, including any reusable callers, older rerunnable runs and
external automation. Preserve the prior workflow states and variable value
in private evidence; do not change organization runner configuration or
Website, Docs, analytics or standalone Shared Edge workflows. Drain active
runs, including approval-waiting jobs; do not assume disabling cancels them.
Cancel only an explicitly authorized legacy Application run and separately
verify the remote process has stopped. Keep repository administration
and rerun authority under coordinated maintenance control.

An authorized operator with an authenticated GitHub CLI and repository
Environment variable/Actions read access can then run the non-mutating check:

```bash
python3 deploy/kaori-cloud/legacy_dispatch_fence.py
```

It requires the explicit protected staging Environment variable value `false`,
the four known
workflow identities in `disabled_manually` state and zero queued,
in-progress, waiting, requested or pending runs, checked twice. An API
failure or malformed result blocks. Repository/organization fallback review
remains a separate operator evidence requirement. This is only a GitHub-side snapshot;
it cannot prevent an administrator from re-enabling or rerunning a workflow,
detect every external caller, or prove the absence of host writers.
Never pass tokens on the command line or commit raw API responses.

Independently verify no active host deployment/restore/rollback,
publication, systemd timer, cron, SSH session or other process can recreate
or mutate the target. Review the effective Application-specific access
paths and maintain exclusive operator control through cleanup and native
installation. A shared account is not evidence of exclusive control.
If that control cannot be established without affecting other workloads,
stop and obtain a separately approved fencing plan. Recheck both the
GitHub-side and host-side fence immediately before any destructive operation.
No receipt or snapshot alone grants authorization. Release automation
reactivation belongs to #6282; do not automatically re-enable legacy dispatch.

## Fixture-qualified cleanup engine

`legacy_cleanup.py` is an internal planning and sequencing module with no
CLI or live Docker mutation adapter. It reuses the read-only ownership
assessment, requires full container/network IDs and the three canonical
volume names with exact logical Compose labels and creation/mount identity.
It blocks on an incomplete canonical volume set, conditional legacy ACME
or certificate volumes, unknown resources, and foreign consumers. Do not
infer historical edge volume ownership from names alone.

The private plan binds the expected host and daemon identities, exact
resource projection and operation list. Explicit confirmation is bound to
the plan SHA-256. Rebuild the plan before execution and compare the
inventory and fence before every operation. Stop Application writers
before PostgreSQL/Redis; remove only stopped containers, then the
unconsumed named volumes and dedicated network. Compare the expected
resource projection after every operation and at completion; any mismatch
or exception stops the sequence without automatic retry or rollback.
Preserve all host paths and mixed backups at this increment.

The injected fixture adapter proves sequence, rejection and preservation
logic only. It does not prove live filesystem ownership, host exclusivity,
or application/public route health. Do not use a generic callback as a
maintenance bypass. The hosted rehearsal below exercises actual Docker
state transitions on a disposable runner. Live activation still requires exact host identity,
admitted replacement, exclusive writer fencing, Shared Edge route
dependencies and independent service health.
Filesystem deletion must be independently allowlisted and ownership
reviewed; no recursive parent cleanup.

```bash
pytest -q tests/contracts/release/test_kaori_cloud_legacy_cleanup.py
```

## Disposable Docker rehearsal

The existing Developer Check hosted focused-validation job runs
`rehearse_legacy_cleanup.py` only for relevant first-party source changes.
The rehearsal requires a GitHub-hosted PR runner in OXY7O/KAORI, the existing
local CI toolchain image, and an unused canonical fixture namespace.
It creates labeled fixture-only containers, volumes and networks; mutations
are constrained to exact newly created identities and the per-run label.
It checks actual Docker stop/remove transitions, foreign workload and
Shared Edge preservation; remaining fixtures are disposed of with the
ephemeral runner. There is no Docker socket mount into the general pytest
container, no live deployment workflow, no global prune and no host
filesystem deletion. Do not invoke this on a self-hosted runner or the
KAORI Cloud host. A rehearsal PASS is not hosted Application UAT.

## Host-bound plan and individual file review

After boundary review, use the exact reviewed source on the intended host
for a read-only plan. Do not run this inside CI or a Dev Container.

```bash
python3 deploy/kaori-cloud/legacy_host_plan.py \
  --target kaori-production \
  --host '<expected-hostname>' \
  --daemon-id '<expected-daemon-id>'
```

The default output contains counts and a plan SHA-256 only. Use
`--private-details` only in the private operator environment to review exact
Docker identities and file metadata; never upload that output. No ENV
contents are read. The digest binds the Docker plan, independent Shared
Edge identity and exact configured alias inventory, host path boundary,
mountpoint inventory and individual file metadata.
The plan is checked against a second inventory and metadata observation.
It is not a lock, signed authorization, or proof of host writer exclusion.

The fixed file review list is derived from the canonical server bootstrap,
deployment and release-state adapters. Only ordinary single-link files
are listed for ownership review; symlinks, nonregular files, mountpoints
and hardlinks block. Metadata alone does not prove Application ownership.
All release directories, trust material, mixed backups, shared edge files,
unknown paths and parent directories remain preserved. No filesystem
operation is emitted, and there is no live apply command in this increment.

A real execution adapter must be separately reviewed against the actual
host plan, approved native replacement, independently verified writer fence
and maintenance authorization. Do not convert plan SHA-256 or a boolean
attestation into authorization to mutate the host. The current source
does not establish a host-wide exclusion mechanism for the shared deployment
identity. Review that boundary before enabling any live destructive CLI.

```bash
pytest -q tests/contracts/release/test_kaori_cloud_legacy_host_plan.py
```

## Execution authority handoff

The current canonical deploy, restore and rollback sources do not establish
a common exclusive host writer lock. A local advisory lock taken only by a
cleanup process would not fence those entry points. Do not implement a
standalone lock, a caller-supplied boolean or a fabricated receipt as proof
of exclusion. Do not revoke or disable a shared deployment account or
runner to solve an Application-only maintenance boundary.

The maintenance owner must record the following in private operator evidence
before the execution adapter can be reviewed for activation:

| Evidence | Required authority or result |
| --- | --- |
| Boundary contract | Accepted #6278/#6279 exact source |
| Replacement | Admitted immutable RC, signed artifact identities and native hosted activation authority (#6026/#6281) |
| GitHub dispatch | Explicit disabled staging Environment variable, absent/false repository and applicable organization values, disabled workflow states, drained runs, and control of rerun/external dispatch |
| Host writers | Enumerated effective writers and access paths; verified Application-specific exclusion that does not disrupt other workloads |
| Docker and edge | Exact host/daemon, reviewed plan digest and private resource identities, independently reviewed active Application route |
| Filesystem | Positive ownership of every proposed path, exact metadata, no shared or mixed resources |
| Preservation | Baseline independent Website, Docs, analytics, Shared Edge and runner health; repeat after cleanup |
| Maintenance | Named authorized operator, approved window, exact reviewed execution source and explicit discard confirmation |

Keep the live apply path unavailable until that boundary is established.
If host access or a dependency is unavailable, report BLOCKED and retain
the legacy instance. Continue the independent release admission and native
readiness work without public cutover. Do not infer a valid fence from an
empty process list or from a successful GitHub-hosted rehearsal.

## Remaining execution gates

- Review #6278 and establish the exact admitted native replacement.
- Fence automatic Application staging publication/deployment, manual
  dispatch, and in-flight jobs and host writers. Do not disable shared runners.
- Confirm actual legacy release/configuration/state file ownership, mount
  boundaries and shared-edge dependency with the operator.
- Admit a separately reviewed live destructive adapter and explicit maintenance
  authorization, verify the exact reviewed host plan and independently verify
  unaffected-service health. Disposable Docker rehearsal passed on predecessor
  SHA `1b29263` (run 48254712832); later source still requires exact-head CI.
- Perform actual decommissioning only in an authorized maintenance window.

No new legacy backup, migration or rollback is required for the disposable
Application instance under the maintainer's one-time exception. Preserve
mixed historical backups and every resource whose ownership is unproven.

## Developer validation

From the repository Dev Container:

```bash
python -m py_compile deploy/kaori-cloud/legacy_preflight.py
ruff check deploy/kaori-cloud/legacy_preflight.py tests/contracts/release/test_kaori_cloud_legacy_preflight.py
ruff format --check deploy/kaori-cloud/legacy_preflight.py tests/contracts/release/test_kaori_cloud_legacy_preflight.py
pytest -q tests/contracts/release/test_kaori_cloud_legacy_preflight.py
```

These tests use in-memory inventory fixtures and do not contact Docker.

Run the dispatch snapshot fixtures with the existing pytest runner:

```bash
pytest -q tests/contracts/release/test_kaori_cloud_legacy_dispatch_fence.py
```

The dispatch fixtures do not contact GitHub. GitHub-side live verification and host writer fencing remain operator-only UAT.

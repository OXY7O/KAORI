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
window with the release and host operators. The current candidate workflow
source (reviewed at `e91c5a0`) uses separate concurrency groups; these are
not a host-wide maintenance lock. The auto-staging variable gates automatic
publication/deployment but does not fence manual dispatch or reconciliation.

The authorized repository administrator must set the repository variable
`KAORI_APP_AUTO_STAGING_ENABLED` explicitly to `false`, then manually
disable the following Application workflows after the immutable replacement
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
variable/Actions read access can then run the non-mutating check:

```bash
python3 deploy/kaori-cloud/legacy_dispatch_fence.py
```

It requires the explicit repository variable value `false`, the four known
workflow identities in `disabled_manually` state and zero queued,
in-progress, waiting, requested or pending runs, checked twice. An API
failure or malformed result blocks. This is only a GitHub-side snapshot;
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

## Remaining execution gates

- Review #6278 and establish the exact admitted native replacement.
- Fence automatic Application staging publication/deployment, manual
  dispatch, and in-flight jobs and host writers. Do not disable shared runners.
- Confirm actual legacy release/configuration/state file ownership, mount
  boundaries and shared-edge dependency with the operator.
- Implement and exercise a separately reviewed explicit destructive mode,
  fresh inventory comparison, exact allowlist, stop/remove order and
  unaffected-service postconditions. Do not treat these fixture tests as a
  destructive rehearsal.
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

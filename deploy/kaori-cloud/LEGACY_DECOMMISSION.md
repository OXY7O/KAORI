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

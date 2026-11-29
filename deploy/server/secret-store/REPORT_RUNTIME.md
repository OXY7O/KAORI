# First runtime ENV relocation — Report S3 (#5532)

DevContainer only, after [DEVCONTAINER.md](DEVCONTAINER.md). Keep DB,
Redis, OpenBao storage DSN, CA, encryption and recovery roots independent.
Only REPORT_S3_ACCESS_KEY_ID and REPORT_S3_SECRET_ACCESS_KEY move together.
Archive must have its own explicit complete pair whenever its S3 profile
exists, including historical artifacts. Verify Archive separately.

With the internal provider registered and dedicated KV v2 mount
`kaori-config` independently approved, set in the ignored local ENV:

    REPORT_S3_CREDENTIAL_SOURCE=env
    REPORT_OPENBAO_PROVIDER_ID=<canonical IntegrationInstance ID>
    REPORT_OPENBAO_VERSION=1

    flask --app run:app report-credentials-store --action plan
    flask --app run:app report-credentials-store --action publish
    flask --app run:app report-credentials-store --action compare

Use a short-lived non-root operator token: lookup-self read, exact metadata
read, exact data read/create. No delete/destroy/wildcard. Publish reads the
local existing ENV pair without display, CAS 0 only. No overwrite or fallback.
If versions differ or material is deleted, stop and inspect native state.

Create a separate `kaori-report-approle` AppRole mount and dedicated role.
Runtime policy name `kaori-report-storage-read`:

```hcl
path "auth/token/lookup-self" {
  capabilities = ["read"]
}
path "kaori-config/metadata/report-storage/s3" {
  capabilities = ["read"]
}
path "kaori-config/data/report-storage/s3" {
  capabilities = ["read"]
}
```

Use non-renewable short-lived service or batch tokens (TTL <=300 seconds),
no default/inherited identity policy. Verify native token lookup and
actual ACL; policy names alone cannot prove global scope. Keep each SecretID in an owner-only regular file outside the worktree
and shared instance volume, no symlink, owned by the actual consumer UID.
Never place it in CLI arguments or app ENV.

### Explicit DevContainer consumer cutover

The opt-in `.devcontainer/compose.report-openbao.yml` overlays only workspace,
reports-worker and maintenance-worker. The latter owns the default Report
storage readiness, verification and integrity queue. Confirm that the actual
Report generation and storage health queue routing matches these workers;
custom queue assignments require separate qualification. The default VS Code Compose profile remains ENV-compatible; a later
recreation without this overlay is not a persistent cutover. Select the explicit
`KAORI Development (Report OpenBao)` configuration for persistent opt-in startup. Do not set the shared .env source to openbao or remove
legacy credentials yet. The overlay blanks the legacy Report pair only for
the three selected services and retains explicit independent Archive credentials.

Use a protected Linux-host directory outside the Git/OneDrive worktree. Create
three distinct SecretIDs on the same scoped runtime AppRole and keep them in
separate owner-only files (`0600`), each owned by the actual container runtime
UID; provision them through an approved hidden-input operator procedure.
Workspace normally runs its application as the VS Code remoteUser, not PID 1;
verify actual web UID, and execute the runtime check as that user. Do not relax
file permissions, add a root exception, or put SecretIDs in the shared instance
volume. The public CA is a separate read-only bind. The same container paths,
RoleID and exact version are used across the three services to preserve
shared readiness/job fingerprints.

From the Docker host with readable canonical Compose input files and the
approved non-secret selectors exported:

    export REPORT_OPENBAO_PROVIDER_ID=<canonical IntegrationInstance ID>
    export REPORT_OPENBAO_VERSION=1
    export REPORT_OPENBAO_ROLE_ID=<dedicated runtime RoleID>
    export INTEGRATION_OPENBAO_ALLOWED_ORIGINS=<approved origin allowlist>
    export KAORI_REPORT_OPENBAO_CA_FILE=<absolute public CA path>
    export KAORI_REPORT_OPENBAO_WEB_SECRET_ID_FILE=<absolute web SecretID file>
    export KAORI_REPORT_OPENBAO_WORKER_SECRET_ID_FILE=<absolute reports-worker SecretID file>
    export KAORI_REPORT_OPENBAO_MAINTENANCE_SECRET_ID_FILE=<absolute maintenance-worker SecretID file>

    docker compose -p kaori-dev -f compose.yml -f .devcontainer/compose.devcontainer.yml \
      -f secrets/devcontainer/compose.host-overrides.yml \
      -f .devcontainer/compose.report-openbao.yml config --quiet

After draining affected jobs and stopping the web process, use the same
Compose arguments with `up -d --no-deps --no-build --pull never workspace reports-worker maintenance-worker`.
Do not include db/Redis or remove orphans. If protected PostgreSQL ENV is
unreadable on WSL/NTFS, stop at config validation; do not weaken its mode or
reset the database. Correct host access through the existing deployment
boundary before recreating consumers. Reattach VS Code without rebuilding
or dropping the explicit overlay, and start the web process with its actual
qualified non-root user. Both checked-in Flask debug configurations inherit
Compose runtime, use the intentionally empty `.vscode/compose-debug.env`, and
set `FLASK_SKIP_DOTENV=1`. Do not point debugpy at shared `.env`. For a direct
DevContainer Flask launch, use the same flag. ENV mode still comes from Compose,
not a second dotenv load. Workspace Python settings also select the empty
ENV file, disable Python terminal ENV injection and retain terminal inheritance.
After updating these settings, stop debugging, close existing integrated
terminals, reload the attached VS Code window (not Reopen/Rebuild Container),
and create a fresh terminal. Existing terminal environments are not repaired
by changing launch.json. Check the new terminal and actual port-5000 listener
and its reload child against Compose before exercising Verify Storage. If
legacy ENV persists, stop debugging and inspect effective remote/workspace
settings, terminal profiles and shell startup; do not print secret values or
work around the boundary by hardcoding Report selectors. Use the already
qualified direct Compose-inherited launch until debugging is accepted.

On each consumer under its actual runtime UID run:

    flask --app run:app report-credentials-store --action verify-runtime

Check the mounted SecretID owner/mode and identical readiness fingerprints.
Verify Reports Storage readiness, generation, download, worker Verify Storage
and Archive restore. Actual S3 operations resolve the current pinned version;
no fallback to ENV or ambient SDK credentials. UI settings are not readiness.
Test stale/denied/sealed conditions only in disposable fixtures.

After acceptance, retain protected independent rollback custody. Remove the
two legacy Report keys from active local ENV only after all actual consumers
are accounted for and the persistent deployment path is admitted. Restart and
verify again; do not remove them while the default launch still uses ENV.
Rotation requires new native version, selector update and requalification.
Rollback: stop consumers, restore full independent legacy pair, explicitly
set source to env, restart and requalify. No production cutover.

No actual provider, data or S3 operation is proven by source changes alone.


### Persistent opt-in startup qualification (#5594)

The nested .devcontainer/report-openbao/devcontainer.json reuses the default
DevContainer settings and Compose inputs, appending the Report overlay last.
It is not a new project, recovery target, or provider bootstrap. Keep the
native secret-store running and unsealed on the existing kaori-dev network.
Do not use this configuration for isolated fresh/recovery projects.

Persist only the approved non-secret selectors and absolute host file paths
listed above in the protected local Compose interpolation input (the existing
ignored root .env, with no duplicate keys). Keep source=env and the legacy
pair until final admission; the overlay is authoritative for its consumers.
On Windows use the actual previously qualified host path syntax and readable
protected PostgreSQL inputs; do not change permissions to work around WSL
access. Validate the full resolved Compose model with config --quiet before
using the VS Code configuration selector. If VS Code does not offer the nested
configuration or proposes removing unrelated services, stop and use the
approved explicit Compose cutover and Attach to Running Container instead.

Do not rebuild merely to validate source. First qualify both debug launch modes
on the running workspace (including the auto-reload child process), then plan
a controlled drained recreation using the opt-in configuration and verify the
three actual consumer UIDs, mounts, selectors, matching fingerprints, fresh
Verify Storage, report generation/download and independent Archive restore.
Repeat the debug launch and readiness check in the existing ENV mode on a
disposable target; do not switch the accepted primary runtime back just for
a test. A configuration file is not evidence of successful VS Code recreation.

### Configuration bootstrap qualification (#5603)

The application loader is independent of Flask's `FLASK_SKIP_DOTENV`.
Its default `KAORI_CONFIG_ENV_MODE=dotenv` retains OS > .env.<APP_ENV> >
.env precedence, including file access failures. Explicit process mode
(`KAORI_CONFIG_ENV_MODE=process`) skips both application dotenv reads;
unsupported modes fail before reading either file. This is a bootstrap
selector, not a credential source selector or an OpenBao fallback.

The candidate mode is intentionally not enabled in shared .env, default
Compose, launch.json, production deployment or the Report overlay yet.
Qualify first in a disposable target with the complete Compose-injected
environment and Flask dotenv loading disabled. Compare effective
configuration in both modes without printing values (including any
environment-specific dotenv settings); do not activate process mode if
a required value is absent or different. Test both launch modes, actual
non-root consumers, readiness and independent Archive behavior. Only
after acceptance may the bounded Report overlay explicitly select it.
Do not set the bootstrap selector in shared .env or grant runtime
additional filesystem access to compensate for missing configuration.

During final G2 re-admission, UID 1000 could not open the Windows-backed
shared .env (observed owner 0:0, mode 0600). Native Windows and container
root reads passed. Targeted ownership correction to 1000:1000, retaining
0600, restored non-root and Windows access; the cause of the ownership
transition was not established. After any host-side selector update,
check file metadata and actual non-root OpenRead on all three consumers
before recreation/admission. Never widen mode, recursively chown the
worktree, run Flask as root or suppress permission errors. Ownership
durability and native opt-in startup remain separately qualified in
#5594/#5603; successful manual correction is not durable evidence.

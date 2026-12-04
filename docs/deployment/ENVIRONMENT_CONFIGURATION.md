# KAORI Environment Configuration

KAORI uses one canonical public product ENV schema with explicit ownership by runtime. The two root templates use identical ordered keys and descriptions; only reviewed worker capacity recommendations differ. The existing disposable RC example and governed server split files are adapter-specific contracts pending native installation consolidation. Real environment files and credentials must never be committed.

## Three supported runtime modes

| Mode | Runtime configuration | Compose authority | Source behavior |
| --- | --- | --- | --- |
| Local development | Root `.env` and ignored `secrets/devcontainer/{postgres-bootstrap,postgres-migrate}.env` (templates tracked under `.devcontainer/examples/`) | `compose.yml` + `.devcontainer/compose.devcontainer.yml` | Bind-mounted working tree, VS Code debugger, automatic Tailwind watcher and guarded virgin-only database bootstrap |
| Governed server (UAT/production) | `/etc/kaori/app.env`, `secrets.env`, `deploy.env`, plus generated release state | `compose.production.yml` + `deploy/server/compose.server.yml` | Admitted immutable image digest; pre-migration backup and deployment verification |
| Local standalone Docker | `example/kaori/.env` copied from its own example | `example/kaori/compose.yml` | Admitted RC image; **not** a live-source development build |

The two local modes have separate Compose project names and persistent volumes. Neither local `.env` is a production/server authority. The server has no single monolithic runtime `.env` file.

## DevContainer PostgreSQL first run — legacy existing-state ENV (#1427)

This section records historical existing-state ENV contracts, not an available
editor profile or fresh native setup. The selectable legacy profile has been removed. The portable native candidate uses the [Development entrypoint](../DEVELOPMENT.md#first-setup--native-dev-container-review-candidate),
Docker-owned per-target private state and scoped credential delivery. It
never places PostgreSQL roots in the application checkout.

On Windows, use the existing **VS Code Windows → Dev Containers: Rebuild
and Reopen in Container** workflow. No WSL Remote or host Python. The
`initializeCommand` invokes disposable `python:3.12-alpine` using
Docker Desktop. It mounts the source plus **read-only PostgreSQL data
volume `kaori-dev_kaori_postgres_data`** so database existence is
checked using `PG_VERSION`, rather than by counting running containers.

| Configuration authority | Local file | Consumers |
| --- | --- | --- |
| App runtime | Ignored root `.env` from tracked `.env.example`; canonical `DATABASE_URL=postgresql://kaori_runtime:<secret>@db:5432/kaori`; application keys, `ADMIN_*`, integrations, Redis | Flask, workspace, workers, Beat |
| DB initial admin and runtime provisioning | Fresh native: private target `postgres-credentials/postgres-bootstrap.env`; existing legacy: ignored `secrets/devcontainer/postgres-bootstrap.env`. Contains `POSTGRES_PASSWORD` and `KAORI_RUNTIME_PASSWORD` | `db` service; explicit native recovery reconciliation only |
| DB schema migration | Fresh native: private target `postgres-credentials/postgres-migrate.env`; existing legacy: ignored `secrets/devcontainer/postgres-migrate.env`. Contains `KAORI_MIGRATOR_PASSWORD` | `db` at initial role creation; guarded `db-first-run` for virgin schema; operator-only `db-bootstrap` for recovery/upgrade |

The existing root `.gitignore` excludes `/secrets/`, and
`.dockerignore` excludes that directory from images. Safe tracked
samples are `.devcontainer/examples/postgres-bootstrap.env.example`
and `.devcontainer/examples/postgres-migrate.env.example`. Active
files are generated once with unique random credentials; do not
paste passwords in GitHub, chat or screenshots.

**Fresh-volume reconciliation:** when root `.env` already contains an
older local `DATABASE_URL`, the initializer may replace it **only if
the inspected PostgreSQL volume is empty** and the URL belongs to
`db:5432/kaori`. It first preserves the original application file as
ignored `secrets/devcontainer/application-env-before-three-role.bak`.
All other application/provider configuration stays. If database data
exists or an existing secret file mismatches `.env`, the initializer
**ABORTS**; there is no silent password rotation, volume deletion or
automatic migration.

The PostgreSQL image creates local `postgres` (bootstrap superuser),
`kaori_migrator` (non-superuser schema owner), and restricted
`kaori_runtime`. The guarded `db-first-run` job automatically invokes
the existing schema/immutable-ledger-grants/RBAC/first-admin bootstrap
**only for a demonstrably virgin local application schema**. Existing or
partially initialized schema never auto-upgrades; first-run failure retains
the existing HTTP 503 **Database Setup Required** operator recovery action:

```powershell
docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml logs db-first-run
docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml run --rm db-bootstrap
```

Workers/Beat remain blocked until schema, grants, and first admin are
admitted. Later schema upgrades still require explicit `--upgrade-only`.


**Security boundary:** these development files are ignored by Git and
Docker build but physically inside a **bind-mounted full repository**;
container processes that can read that workspace may read the files.
Use only in trusted local DevContainer. This is **not** production-grade
credential isolation and must not replace the segregated server
`/etc/kaori/{app,secrets,deploy}.env` or DBA-controlled credentials.
See [the first-run runbook](../operations/devcontainer-postgres-first-run.md).

**Historical local credential-store migration (#1499 → #1500):** a
populated `kaori-dev_kaori_postgres_data` volume plus legacy
`kaori-dev-pg-admin-secrets`/`kaori-dev-pg-migrator-secrets` volumes
can require **manual read-only recovery** of the original role passwords
into the ignored repo-local ENV files. Do not regenerate passwords or
delete PGDATA. The controlled PowerShell command and all preconditions
are documented in the [first-run runbook](../operations/devcontainer-postgres-first-run.md#one-time-recovery-after-upgrading-from-docker-secret-volumes-1499--1500).
This recovery never applies to production or external PostgreSQL.

### Production database authority is separate

Current `deploy/server` behavior is still bundled PostgreSQL + Redis
with migration using existing application environment. The approved
production **target** splits provisioner, migration-only DDL authority,
and restricted runtime for bundled or DBA-external PostgreSQL. DBA-managed
deployments may provide only a restricted runtime login and execute
reviewed SQL changes themselves; no DBA password enters Flask/worker
environments. The external server adapter and DBA SQL migration package
are NOT production-ready just because this DevContainer flow exists.
See [production DBA migration-contract draft PR #1463](https://github.com/OXY7O/KAORI/pull/1463)
and implementation authority #1439/#1440. Existing release/rollback
gates and UAT continue to apply.

## Environment authorities

Use the template that owns the runtime you are configuring:

- The root `.env.example` and `.env.production.example` share one product installation candidate schema. Only inventory/report worker capacity recommendations differ. The existing contributor Docker initializer still consumes the root default example; runtime identity and connections are adapter-owned.
- `example/kaori/.env.example` is the intentionally minimal **disposable RC-image** example. It may omit optional settings and relies on safe application defaults baked into the image where appropriate; it is not a production template.
- `deploy/env/app.env.example` owns portable **production application configuration**.
- `deploy/env/secrets.env.example` owns **production runtime secrets**. Example values must remain placeholders; real credentials must not be committed.
- `deploy/env/deploy.env.example` owns **deployment-adapter configuration** used by the production deployment machinery.
- `KAORI_IMAGE`, `APP_VERSION`, `APP_BUILD_SHA`, and `APP_BUILD_DATE` are **generated immutable release identity**. They are supplied by the release process and intentionally do not belong in persistent production templates.
- Optional feature and provider configuration belongs to its documented application authority when enabled; minimal examples may omit it intentionally. LDAP TLS trust is configured in Access > Identity Providers (System CA or uploaded public CA); no manually placed LDAP CA file or ENV selector is used.
- Self-hosted ntfy notification delivery (issue #1458) requires operator-approved `NOTIFICATION_NTFY_ALLOWED_ORIGINS` (comma-separated HTTPS origins, including explicit ports when applicable). Both development `.env.example` and production `deploy/env/app.env.example` default this value to empty, which **blocks** all ntfy publishing until expressly configured. `NOTIFICATION_NTFY_CA_BUNDLE` optionally points to a trusted CA bundle file accessible to the application/worker for approved internal TLS endpoints; empty uses the system CA store and never disables TLS certificate validation. Approving an origin does **not** pin its resolved IP or enforce egress policy: network restrictions and DNS/rebinding controls are still required. Keep Bearer credentials in encrypted channel secrets, never in application templates.

`.env.production.example` is a product installation candidate, not an admitted production deployment instruction. The existing governed server still consumes the split authorities under `deploy/env/` plus generated release identity until the shared native engine is qualified.

## Why adapter-specific templates differ from the canonical product schema

The contributor adapter uses one shared Compose connection mapping across workspace, workers, Beat and database bootstrap jobs. Native startup overlays replace credential delivery; each service retains its own readiness and migration controls. This is a source-level consolidation only: normal VS Code startup still uses the transitional ENV initializer until a cross-platform native bootstrap/reopen contract is implemented (#5965, #5636). The current unauthenticated Redis URLs remain transitional until #5967; they are not a product security baseline.

`WAIT_FOR_SCHEMA` is a development/Dev Container orchestration control. The committed development template documents it as `false`, while the Dev Container worker and Beat service definitions override it to `true` so background processing waits for the exact current Alembic migration head. It is not a production application setting; production keeps the governed backup/migration/start sequence.

The disposable RC-image example is intentionally minimal because it runs an already-admitted production image. It overrides only release identity, disposable local credentials/bootstrap values, localhost publication, and proxy trust; reviewed safe application defaults remain owned by application source and the image.

Production is intentionally split by responsibility so portable application policy, runtime secrets, deployment-adapter settings, and generated immutable release identity can change independently without recreating a monolithic environment file.

## Naming contract

Environment-specific prefixes are not used for application settings. Fresh development and server examples independently default Report and Archive to Local. Domain UI owns new destination and encrypted static credentials; server admission and complete legacy ENV retirement remain separate (#5822). Existing deployment-owned runtime paths and compatibility keys use the same canonical names:

- `REPORT_*` controls report storage, staging, delivery, and report worker behavior.
- `ARCHIVE_*` controls reusable archive storage and lifecycle behavior.
- `KAORI_PUBLIC_BASE_URL` is the canonical externally reachable KAORI URL used by generated links and outbound notifications.
- `REGISTRY_SECURITY_*` controls the provider-neutral Artifact Registry Security queue and bounded worker capacity; it is not Harbor-specific.

Legacy `DEV_REPORT_*`, `DEV_ARCHIVE_*`, `PROD_REPORT_*`, `PROD_ARCHIVE_*`, and `REPORT_PUBLIC_BASE_URL` keys are not supported.

## Operational groups

The environment templates document these runtime groups:

- application identity, release metadata, public URL, and integration credential encryption;
- database, Redis, rate limiting, authentication, and reverse-proxy trust;
- Kubernetes Secret reveal and TLS certificate governance windows;
- report/archive storage and data-retention policy;
- integration runtime monitoring and validation workers;
- Artifact Registry security, analytics, forecasting, report, maintenance, and resolver workers;
- Object Storage inventory usage-statistics policy;
- Alert Intelligence notification-dispatch scheduling and delivery retry/timeout controls.

Provider credentials for platform Notification Channels are **not** environment variables. Notification Channels store provider credentials encrypted per channel. `ALERT_INTELLIGENCE_NOTIFICATION_*` and `NOTIFICATION_DELIVERY_*` only control the background dispatcher and provider delivery policy.

Scheduled Reports use reusable Notification Channels configured under Integrations. Provider credentials stay encrypted per channel in the database; report schedules store only selected channel identities.

## Production internal provider DNS and TLS authority

The governed server deploy adapter mounts the **host-approved public CA
directory** `/etc/kaori/trust` read-only at `/run/kaori/trust` for only
the `web`, `validation-worker` and `runtime-worker` services. It does
not mount the DevContainer's ignored `secrets/trust/` checkout directory;
the host bootstrap creates an empty trust directory without populating
certificates. Production applications retain the existing split config
and immutable release identity.

The `deploy/env/app.env.example` template documents optional,
blank-by-default `KAORI_LDAP_CA_BUNDLE`,
`INTEGRATION_VAULT_ALLOWED_ORIGINS` and
`INTEGRATION_VAULT_CA_BUNDLE`. Set these in
`/etc/kaori/app.env` only after the approved CA and provider endpoint
are available. The LDAP bind password remains in
`/etc/kaori/secrets.env`. An environment change requires a governed
recreation to reach the web process; the read-only volume persists
across application restarts, releases and rollback.

Corporate DNS/AD PKI own authoritative records and certificates.
For Kubernetes, CoreDNS forwarding and Pod ConfigMap trust mounts
are a **reference architecture only**, not an active KAORI production
adapter. Production static `extra_hosts` requires a separately admitted,
deployment-managed change rather than reusing the ignored DevContainer
override. For exact host commands, safe Compose inspection, TLS
verification, certificate authority vs self-signed leaf conditions,
UAT evidence and rollback see
[Production internal DNS and provider CA trust](../operations/production-provider-dns-trust.md).

## Production validation

Before deploying production configuration, populate the split production authorities under `deploy/env/`, supply release identity through the release process, and run:

```bash
python scripts/verify_environment_contract.py
python scripts/validate_production_env.py
```

`verify_environment_contract.py` protects the one-owner split production contract, development contract, local standalone Compose queue/port boundaries, sensitive-key placement, deployment-adapter ownership, generated release identity, and candidate product template parity and private/adapter-owned input exclusion. `validate_production_env.py` validates security-sensitive and operational production values such as URLs, credentials, queue names, worker limits, notification delivery controls, and TLS governance windows.


## Authentication protection authorization (#5326 / #4014)

The portable non-secret application controls below are documented in root `.env.example` and `deploy/env/app.env.example`, all default false. The intentionally minimal standalone RC example inherits these safe application defaults; both root product candidates preserve the same security defaults.

| Variable | Default | Authority / meaning |
| --- | --- | --- |
| `AUTH_LOCKOUT_MONITOR_ALLOWED` | `false` | Explicit environment authorization for a qualified Monitor Only transition. |
| `AUTH_LOCKOUT_ENFORCEMENT_ALLOWED` | `false` | Separate authorization for a qualified Enforced transition from Monitor Only. |
| `AUTH_BREAK_GLASS_RECOVERY_ALLOWED` | `false` | Authorization for a single isolated interactive Bot Protection or Login Protection recovery CLI invocation; never enable in persistent runtime configuration. |

The first two controls do not change committed policy by themselves or attest UAT. The third is not a login bypass or secret and is not a persistent deployment option. Production environment validation rejects a true persistent recovery flag; the approved operator supplies it only to a single already authorized management CLI process. See the [Break-Glass runbook](../authentication/BREAK_GLASS_RUNBOOK.md). No new runtime secret or environment credentials are introduced.


`AUTH_ABUSE_SIGNAL_ENABLED=false` is an opt-in observe-only control for the existing fast signal worker (#5420), documented in both canonical application examples. The minimal RC example inherits the safe default. It is independent of Login Protection activation flags and does not change authentication enforcement; do not enable before hosted capacity, privacy and notification qualification.


`AUTH_LOGIN_ORIGIN_BUDGET_ENABLED=false` (#5442) is an optional uniform short-lived origin/identity request budget (candidate 3/60s) within existing Login Protection modes. Both canonical application examples define false; minimal RC inherits false. This is not a secret and does not activate Login Protection. Set consistently across web instances only while the committed policy is Disabled; qualify effective trusted proxy origin, shared Redis topology, candidate threshold, observation volume and recovery in Monitor Only before approving Enforced. No automatic runtime activation.

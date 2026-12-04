# KAORI Development Environment

For the canonical start/stop sequence, production startup boundary, and runtime troubleshooting order, see `docs/RUNNING.md`. For the layered test strategy and release commands, see `docs/TESTING.md`.

KAORI development uses VS Code Dev Containers and Docker Compose. Python, Flask,
PostgreSQL, Redis, Node.js, Tailwind, and development linters run inside Linux
containers. A host `.venv` is not required.
Development images provide a container-local `XDG_CACHE_HOME=/tmp/.cache`
owned by the non-root `vscode` identity (0700). Fontconfig cache writes do not
require changes to checkout permissions or protected startup material. Verify
actual rendering and the absence of cache errors on a rebuilt candidate.

See the [environment configuration guide](operations/environment-configuration.md) before editing `.env`. The default fresh Development review candidate reuses the [native-first OpenBao lifecycle](../deploy/server/secret-store/FRESH_INSTALL.md); existing legacy deployments retain their original profile. Native fresh provisioning is a review candidate; native paired recovery and explicit upgrade remain gated. Do not regenerate signing/encryption material or assume provider IDs on a new target.

## First setup — native Dev Container review candidate

The default **KAORI Development** profile targets ordinary native Windows,
WSL, Linux and macOS checkouts using the same Linux native lifecycle. This
is a review candidate, not admitted platform support. Linux native and macOS
human UAT are deferred pending device availability; Windows and WSL
regression require actual runtime evidence.

Prerequisites: Git, VS Code with Dev Containers, host Python 3.10+ available
as the executable `python`, a local Linux Docker Engine 29.7.2 or newer with
Compose, a private desktop terminal, and an unused loopback port 5000.
Windows uses Docker Desktop Linux containers and the local named pipe, not
WSL Remote. macOS uses Docker Desktop and Terminal. Linux/WSL uses the local
rootful Unix socket, UID/GID 1000 and a supported desktop terminal (Windows
Terminal for WSL). Native x86-64 and ARM64 engine architectures are allowed;
all pinned image manifests and actual ARM64 execution remain to be qualified.
Do not force emulation or bypass Docker Desktop socket restrictions.

Use a new, ordinary, trusted Git clone outside OneDrive, iCloud or other
shared/synchronized paths. Do not update the checkout of an existing native
target to adopt this layout; keep its exact source and independent recovery
custody. The portable candidate has no migration from previous prerelease
local targets.

```bash
git clone --branch kaori/review/staging-uat https://github.com/OXY7O/KAORI.git
cd KAORI
code .
```

Select **KAORI Development** and **Reopen in Container**. The host
initializeCommand binds a unique project to the canonical host checkout,
builds the temporary trusted Linux operator image and opens a separate
private terminal for native init/unseal, recovery custody and first
administrator when needed. It reuses the existing native bootstrap,
registration, schema and worker-before-Beat admission. No manual project
or port selection is needed. Do not record the private terminal or start
a second bootstrap. Only status returns to the editor. Once
KAORI_DEVCONTAINER_READY=PASS is reported, press F5 (KAORI: Flask Debug)
and visit http://localhost:5000/auth/login.

### Portable operator trust and storage

The temporary setup operator has local Docker daemon authority. A socket
mount is a privileged trust boundary even without privileged container mode;
use only reviewed trusted source and your own approved local Docker engine.
The operator starts as root only to admit the volume ownership and daemon
socket group, then executes the canonical lifecycle as UID/GID 1000. It
has no network attachment and is removed after its operation. No socket
mount is granted to the application workspace or application services.
Docker administrators remain trusted; named-volume permissions do not
isolate secrets from a daemon administrator.

The named volume `kaori-dev-native-portable-state-v1` retains per-project
private POSIX state, including PostgreSQL roots, provider configuration,
PKI, protected startup envelopes and lifecycle receipts. Private directories
and files retain their existing 0700/0600 and provider-specific ownership.
Consumers receive only reviewed volume subpaths; the operator reads private
service ENV inside Linux. Checkout bind metadata may use Windows drive paths
or POSIX paths. The operator admits a source only after matching the Windows
host binding (when applicable), verifying a Compose model with read-only
binds and challenging both directory and file mounts in a disposable
non-root child. A Docker Desktop VM path is only a tested candidate, never
assumed to exist. The synthetic checkout marker is removed after verification;
no private material or Docker socket is mounted into that child. The checkout holds application source, non-secret
runtime configuration and a generated workspace-only Compose model. That
model binds the admitted project, existing network and volumes and excludes
infrastructure service definitions and private infrastructure ENV. Do not
run the base or legacy Compose files directly against a portable project.
Host-specific Compose overrides are not admitted for this candidate.

Reopen inspects the same target; rebuild must reuse the same database,
provider and startup envelopes. Stopped/sealed infrastructure uses the
existing guarded start path and original recovery shares. Incomplete
transactions fail closed; no implicit schema upgrade or provider init.
Actual first-run, reopen/rebuild, Fontconfig rendering and login require
human UAT. Portable backup/restore and upgrade orchestration are not yet
exposed; do not operate these through the legacy or direct Linux host CLI.

The former **KAORI Development (Existing ENV - Legacy)** profile remains
existing-state only for matching fixed `kaori-dev` installations.
Never switch an installed checkout between these modes.

## Existing legacy configuration

The following ENV and fixed-project commands describe existing matching
legacy deployments only, not the native first-run candidate.

**Local ENV layout:** private ignored `.env` stays the normal
application configuration and uses only `kaori_runtime`
`DATABASE_URL`. Privileged PostgreSQL credentials are created under
ignored `secrets/devcontainer/postgres-bootstrap.env` and
`postgres-migrate.env`, with safe `.example` files under
`.devcontainer/examples/`. The initializer accepts a new configuration with no
configured database URL (or the canonical placeholder). Existing configured
URLs require matching credential files; there is no legacy backup, import
or URL reconciliation. It refuses populated data without matching secrets,
without rotating credentials or removing data.

These repo-local secrets are convenient for **trusted development** but
visible to anyone/process with access to the bind-mounted source.
They are never Git-tracked or copied into Docker images; production
continues using separate controlled secrets and DBA migration authority.

**Existing local `.env` permissions (#4993):** On a POSIX filesystem, the
DevContainer initializer restricts an existing `.env` to mode `0600` and
verifies the mode **before reading or rewriting credential-bearing content**.
If it cannot apply or verify private permissions, initialization stops;
re-running with an unchanged `.env` also checks its mode. This guard does
not encrypt the local file or replace the host's access controls.

On a Windows Docker Desktop bind mount, Linux `chmod` or a reported `0600`
inside the container **does not attest the effective Windows NTFS ACL**.
OneDrive, WSL/DrvFs, and synced/shared workspaces may have independent host
access rules. Use only a trusted local checkout, review and restrict the
actual Windows host ACL and authorized workspace access before storing
credentials; if that cannot be established, treat confidentiality as
**NOT VERIFIED** and stop sensitive local setup. Do not assume running
`chmod`/`chown` in WSL fixes Windows host permissions or use privileged
Compose, weakened file permissions, or regenerated database credentials
as a workaround. The [first-run runbook](operations/devcontainer-postgres-first-run.md)
retains the data-preserving recovery procedure.
See [Environment Configuration](deployment/ENVIRONMENT_CONFIGURATION.md)
and [first-run runbook](operations/devcontainer-postgres-first-run.md).

A fresh or reset `kaori_node_modules` volume must complete `npm ci` and frontend verification before the watcher can work. **Start `KAORI: Watch Tailwind CSS` manually after Dev Container startup reports ready; it never auto-starts on folder open.** The `postCreate` lifecycle no longer forces an unconditional global npm upgrade, and `postStart` avoids rebuilding unchanged assets. If lifecycle startup fails, resolve that failure before treating the watcher as ready.

The application is available at `http://localhost:5000`.

### PostgreSQL least-privilege runtime (existing DevContainer databases)

Capsule Release's immutable START ledger requires the application and all
Celery/Beat workers to use a **non-owner** PostgreSQL role. Older local
databases may have been initialized and used entirely as `kaori` (owner);
that role must not perform the Capsule restart/provider handoff. The
data-preserving, opt-in procedure is documented in
[`DevContainer PostgreSQL runtime-role cutover`](operations/devcontainer-postgres-runtime-role.md).

For a **new** PostgreSQL volume, use the [three-role first-run runbook](operations/devcontainer-postgres-first-run.md).
It automatically provisions `postgres` (local bootstrap), `kaori_migrator`
(non-superuser DDL owner) and `kaori_runtime` (restricted application login)
without creating application tables in PostgreSQL initdb. The guarded
one-shot first-run service initializes virgin schema/admin, and the existing
setup page remains the failure-recovery path. Privileged credentials must
not be loaded into normal worker/Flask environments.

The historical #1405 data-preserving cutover runbook is only for old owner-role
clusters. Its `KAORI_DEV_RUNTIME_DATABASE_URL` override is **not** the active
DevContainer Compose contract. Never delete a database to fix grants.

### Existing legacy Dev Container Compose lifecycle

The existing legacy profile uses the isolated Compose project **`kaori-dev`**. The native default uses its checkout-bound project and must not be operated with the fixed-project commands below. VS Code is configured with `shutdownAction: none`, so closing or reloading the editor does not stop PostgreSQL, Redis, Celery workers, or Beat. All development services use restart policies, and Celery workers have queue-appropriate graceful shutdown windows.

Use the merged development Compose definition for host-side lifecycle commands:

```bash
docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml ps
docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml logs --tail=100
docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml down --remove-orphans
```

Do not use plain `docker compose down` to manage the Dev Container. The plain root Compose project is a separate `kaori` boundary; the supported development runtime is `kaori-dev` through the merged files above. Never use `down --volumes` during normal development: a destructive reset requires separate scope and operator authorization.

On a fresh or reset PostgreSQL volume, the workspace remains available immediately, while every Celery worker and Beat waits at the shared database entrypoint until the database reaches the current Alembic migration head. DevContainer creates roles and the guarded db-first-run job applies Alembic **only when the application schema is virgin**. On failed/partial initialization press F5 to view **Initialization Required**, then run `docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml run --rm db-bootstrap` from Windows PowerShell on the host. Workers/Beat remain gated until schema, immutable-ledger grants and first-admin readiness pass. Before launching Beat, the same bounded worker admission check used by the isolated native lifecycle requires ten distinct successful Celery replies; missing or duplicate replies leave the scheduler stopped until the service retries successfully. Future schema upgrades use the same one-off service with `sh scripts/devcontainer/bootstrap-db.sh --upgrade-only`, without recreating the administrator.

Equivalent terminal launch inside the Dev Container:

```bash
flask --app run:app run --host=0.0.0.0 --port=5000 --debug
```

## Daily workflow

For the native default, use Reopen/Rebuild in Container to manage the workspace; do not run the fixed-project migration or worker commands against it. Runtime schema changes require explicit review under the native lifecycle. The existing legacy profile retains its guarded migration procedure.

Python and Jinja changes are visible immediately through the bind-mounted source.
The Flask debugger starts without rebuilding the image. Rebuild the Dev Container
only after changing the Dockerfile or Python dependency files.

Useful VS Code tasks:

- `KAORI: Database Upgrade` — fails closed inside the DevContainer; the fixed-project host migrator is for legacy only, not the native default.
- `KAORI: Database Current`
- `KAORI: Ruff Check`
- `KAORI: djLint Check`
- `KAORI: Watch Tailwind CSS`
- `KAORI: Build Tailwind CSS`
- `KAORI: Developer Check Plan` — resolve the same path-aware validation plan used by GitHub Actions against `kaori/staging`.

### Compiled CSS is a local build artifact

`frontend/styles.css` and the KAORI templates are the source of truth for
Tailwind/Violet utilities. `app/static/css/output.css` is generated by
`npm run build-css`, the DevContainer frontend bootstrap, and the canonical
frontend/functional quality gates. **Do not commit the compiled file**; it is
ignored by Git and the Docker build context. Keep the existing pinned vendor
JavaScript assets, font, and manifest under their approved source control.

A source archive built with `scripts/build_source_archive.sh` intentionally
omits generated CSS. The Docker production `frontend-build` stage compiles
it independently. For legacy runtime ZIP packaging,
`scripts/build_runtime_archive.sh` installs lockfile-pinned npm dependencies,
rebuilds and verifies frontend assets, and fails if the ZIP lacks CSS or vendor
runtime assets. Do not distribute an archive built from stale local CSS.

### Chromium / Playwright browser tests

The **development** Docker image installs the locked Playwright Chromium browser
and required Linux libraries during image build, using the same
`PLAYWRIGHT_BROWSERS_PATH=/ms-playwright` as the canonical CI toolchain.
This is a shared, read-only browser installation for both the `vscode` and
`root` container users; the executable must not depend on either user's
`~/.cache/ms-playwright`. The production image does not contain this browser.

After pulling a Dockerfile change, use **Dev Containers: Rebuild and Reopen in
Container** (not only restart or `git pull`). In the new container, check the
browser environment with the existing test harness:

```bash
python -m playwright --version
echo "$PLAYWRIGHT_BROWSERS_PATH"
python -m pytest -q -x --tb=short tests/ui/test_accessibility_disclosures.py \
  -k user_menu_is_accessible_disclosure_and_escape_restores_focus
bash scripts/quality_gate.sh --tests
```

A pre-existing container image can report `BrowserType.launch: Executable
doesn't exist` even though `playwright` is installed as a Python package.
Rebuild to install the matching browser and system libraries; do not skip
Chromium cases, change viewport assertions, or mark Functional/E2E PASS on a
missing-browser error. Preserve `app/static/css/output.css` worktree changes
for review because `--tests` rebuilds CSS.

### Engineering Evolution v2 development tracks

KAORI supports two context-sensitive inner development loops with one governed delivery outcome:

- **Local-First / Dev Container** — preferred for larger feature work, UI/UX iteration, provider/infrastructure workflows, or broad refactoring where repeated GitHub CI round-trips would dominate feedback time.
- **GitHub-First** — preferred for bounded fixes, documentation, small refactors, and narrow changes where Draft PR Developer Check remains the fastest useful loop.

The tracks do not create separate quality or release paths. Both converge at the frozen-candidate boundary and require exact-head Developer Check, Full Admission, `kaori/staging` integration, applicable UAT, and governed promotion.

For Local-First work, inspect the authoritative plan before candidate freeze:

```bash
python scripts/developer_check_plan.py --base kaori/staging --head HEAD
```

The planner selects existing KAORI validators and focused pytest ownership from the current diff. It does not replace Full Admission. Shared/authority changes widen fail-safe; capability-aware narrowing is introduced only where an explicit test ownership boundary exists.

## Dependency updates

### Toolchain version authority

KAORI targets **Node 22.23.2** and declares **npm 10.9.9** as the package-manager authority in `package.json`. CI and the frontend-image build explicitly install npm 10.9.9. The default native workspace uses the dedicated development-editor image with Node 22.23.2 and npm 10.9.9. The existing legacy profile retains its locked Node feature. The Dev Container lifecycle deliberately avoids a network-dependent global npm upgrade every time the container is created. `npm ci` installs exactly the committed frontend dependency tree from `package-lock.json`. For intentional lockfile regeneration, use the declared npm 10.9.9 toolchain. Changing the legacy Dev Container feature major requires normal regeneration of `.devcontainer/legacy/devcontainer-lock.json`; do not edit the lock by hand.

npm 12.0.2 was reviewed but is deliberately **deferred**. Its Node 22 engine floor is satisfied by Node 22.23.2, but adopting npm 12 would introduce a separate package-manager major lifecycle across Dev Container, CI, and frontend builds. KAORI stays on the latest reviewed npm 10 patch for this maintenance line instead.

The frontend dependency intake now pins **Tailwind 4.3.4** and **Prettier 3.9.10** in `package.json` and `package-lock.json`. These replace the previously deferred patch candidates. Each grouped version update must be adopted from the package-manager-generated lockfile through the **normal package-manager workflow** on an issue-linked trusted KAORI branch, then verified against generated CSS, formatting, vendor assets, security, responsive/visual browser gates and applicable human UAT. The lockfile must never be edited manually to force package versions or integrity hashes.

The #4976 security remediation for CVE-2026-112366 uses Tailwind's official `@tailwindcss/postcss` 4.3.4 integration and PostCSS 8.5.33, with the existing Tailwind engine and Lightning CSS minification. It removes the CLI/Parcel watcher/picomatch dependency path rather than excluding development dependencies from npm audit. `npm run build-css` and `npm run watch-css` both use `scripts/build_css.mjs`; watch mode uses Node's built-in filesystem events for `frontend`, `app/templates`, and `app/static/js`, without a separate glob-matching package. The same generated CSS path, browser assets, package-manager version, and admission gates remain authoritative. Restart the manually started watcher after changing its build script or installing a changed lockfile.

Edit `requirements/base.in` for runtime dependencies and `requirements/dev.in`
for development-only tools. Then run inside the Dev Container:

```bash
pip-compile requirements/base.in --output-file requirements/base.txt
pip-compile requirements/dev.in --output-file requirements/dev.txt
```

Rebuild the Dev Container after regenerating either lock file.

For npm dependency changes, update `package.json` and regenerate `package-lock.json` with the pinned package manager:

```bash
npm --version
npm install --package-lock-only
npm ci
npm run prepare-frontend
```

The expected npm version is `10.9.9`; stop if a different package-manager version would rewrite the lockfile.

## Removing the host virtual environment

Delete the Windows or macOS `.venv` only after the Dev Container can start Flask,
run migrations and build Tailwind successfully. The canonical
Python interpreter is `/usr/local/bin/python` inside the container.

## Artifact Registry security worker

Artifact Registry Security uses a dedicated `registry-security-worker` so long-running provider security
collection cannot consume inventory-worker capacity. The worker consumes
`REGISTRY_SECURITY_CELERY_QUEUE` (default `registry-security`) with bounded source-level concurrency.
The fleet job may run multiple Registry instances concurrently, but repository/artifact work remains inside
the provider collector; KAORI does not create one Celery task per artifact.

After pulling a change that adds or modifies this worker, rebuild/reopen the Dev Container. Useful checks:

```bash
docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml ps registry-security-worker
docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml logs --tail=100 registry-security-worker
celery --app celery_worker:celery_app inspect active_queues
celery --app celery_worker:celery_app inspect registered
```

Expected evidence includes `registry-security@...` consuming `registry-security` (or the configured queue)
and advertising all Artifact Registry Security orchestration/source/finalization tasks.

## Reports worker

The Dev Container starts a dedicated `reports-worker` service automatically. It consumes the queue configured by `REPORTS_CELERY_QUEUE` and identifies itself as `reports@<container-hostname>`. Manual generation, scheduled report dispatch, and generated artifact delivery all use this same queue contract.

After pulling a change that adds or modifies worker services, run **Dev Containers: Rebuild and Reopen in Container**. To start or inspect the service directly from the host:

```bash
docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml up -d reports-worker
docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml ps reports-worker
docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml logs --tail=100 reports-worker
```

From the Dev Container terminal, verify the worker registration and queue subscription:

```bash
python scripts/verify_reports_worker_runtime.py
celery --app celery_worker:celery_app inspect active_queues
```

Expected evidence includes a worker named `reports@...` with the `reports` queue, or the custom queue value configured in `REPORTS_CELERY_QUEUE`. Existing messages retained by Redis begin processing as soon as the worker subscribes.

### Interrupted native infrastructure initialization

Keep the private setup terminal open on failure and retain the target's
containers, volumes, ignored ENV and host state. The host adapter reports
`KAORI_PREINIT_PHASE` and `KAORI_PREINIT_RESULT` from a private names-only
receipt. This is preparation progress, not a readiness or recovery authority.
It contains no command output or credentials. Do not record the private
terminal. If a disposable failed target has lost its credentials, do not
retry or reconstruct them against retained data. Use a distinct virgin
checkout (a local Git clone may reuse existing Git objects). Report only
the first non-secret error, phase marker and target-scoped container status.

# KAORI Development Environment

For the canonical start/stop sequence, production startup boundary, and runtime troubleshooting order, see `docs/RUNNING.md`. For the layered test strategy and release commands, see `docs/TESTING.md`.

KAORI development uses VS Code Dev Containers and Docker Compose. Python, Flask,
PostgreSQL, Redis, Node.js, Tailwind, and development linters run inside Linux
containers. A host `.venv` is not required.
Development images provide a container-local `XDG_CACHE_HOME=/tmp/.cache`
owned by the non-root `vscode` identity (0700). Fontconfig cache writes do not
require changes to checkout permissions or protected startup material. Verify
actual rendering and the absence of cache errors on a rebuilt candidate.

See the [environment configuration guide](operations/environment-configuration.md) before editing `.env`. The default fresh Development review candidate reuses the [native-first OpenBao lifecycle](../deploy/server/secret-store/FRESH_INSTALL.md); the obsolete selectable ENV DevContainer profile has been removed. Historical installations retain their exact original source and state; no implicit migration or reset is admitted. Native fresh provisioning is a review candidate; native paired recovery and explicit upgrade remain gated. Do not regenerate signing/encryption material or assume provider IDs on a new target.

## First setup — native Dev Container review candidate

The default **KAORI Development** profile targets ordinary native Windows,
WSL, Linux and macOS checkouts using the same Linux native lifecycle. This
is a review candidate, not admitted platform support. Linux native and macOS
human UAT are deferred pending device availability; Windows and WSL
regression require actual runtime evidence.

### Before opening the Dev Container

Use Git, VS Code with Dev Containers, host Python 3.10+ available as `python`,
a local Linux Docker Engine 29.7.2 or newer with Compose, and a private desktop
terminal. Keep local ports 5000 (native lifecycle prerequisite) and 5443
(browser HTTPS) available. Windows native uses the Docker Desktop Linux named
pipe; macOS uses Docker Desktop and Terminal. Linux/WSL uses the local rootful
Unix socket, UID/GID 1000 and a supported desktop terminal (Windows Terminal
for WSL). x86-64 and ARM64 are candidate engine architectures; actual platform
and image qualification remain separate. Do not force emulation or bypass
Docker access restrictions.

Decide which **one** Development target you are opening:

- **Fresh, only after approval:** use a trusted, clean clone outside
  synchronized storage. An empty Docker listing does not make a used checkout
  virgin: ignored configuration, private state and receipts can remain. Do not
  reuse old provider IDs or startup receipts. Preserve any earlier target and
  its independent recovery custody; do not run both as a workaround.
- **Existing:** open its original checkout and local Docker context. Reopen
  reuses that target; a stopped or sealed target uses the guarded start path and
  original authorized recovery shares. If the source or target fails the
  compatibility check, follow the recovery table below rather than reinstalling.

If `.devcontainer/automation-worker-image` is present, the exact approved
digest must be cached in the same Docker context before a portable install or
guarded start. After verifying the publication's signature, provenance and
SBOM, users on Linux/WSL can fetch the pinned package from the trusted checkout:

```bash
docker pull "$(cat .devcontainer/automation-worker-image)"
```

The adapter checks the cached digest before opening the private setup
terminal. This package prerequisite is not a second KAORI instance, a live
worker measurement, SSH qualification, or permission to use Kubespray.

### Open, wait for readiness, and sign in

1. Open the approved checkout in VS Code. Use **Dev Containers: Reopen in
   Container** with the **KAORI Development** profile. The initializer selects
   the project for the checkout; do not start a second installer or select a
   different project or port to work around a failure.
2. If the initializer opens a private setup terminal, the deployment operator
   follows its native OpenBao initialization or unseal and first-admin prompts.
   Keep recovery material in independent protected custody. The installer owns
   provisioning, registration, schema and startup order. Do not record prompts,
   run manual signing or bootstrap commands, or enter deployment material in the
   KAORI web UI. On an admitted existing target, use the existing administrator.
3. When the Dev Container reports `KAORI_DEVCONTAINER_READY=PASS`, select
   **KAORI: Flask (HTTPS)** in Run and Debug and press **F5**. Use the private
   local listener at `https://localhost:5443/auth/login`. Follow [Local HTTPS in
   VS Code](RUNNING.md#local-https-in-vs-code) for certificate trust. A recreated
   workspace can have a new localhost certificate; the launcher does not
   update trust and does not silently fall back to a different port. Do not
   proceed through a certificate warning. Port 5000 remains an explicit HTTP
   debug option, not the automation review path.
4. On an approved candidate, verify the source and the same private listener.
   Run Git from the selected checkout and the HTTP probes from a host shell
   that trusts the local certificate:

    ```bash
    git status --short
    git rev-parse HEAD
    curl --fail --silent --show-error https://localhost:5443/health/live
    curl --fail --silent --show-error https://localhost:5443/health/ready
    ```

    Expect no unexpected source changes, the exact reviewed SHA, HTTP 200 with
    `status: ok` for liveness, and HTTP 200 with `status: ready` and healthy
    PostgreSQL and configured Redis for readiness. An unavailable dependency
    yields readiness HTTP 503. Then sign in with the authorized administrator
    and verify the authenticated KAORI landing page. The post-start marker,
    health probes and browser login are separate observations; if no target was
    run, record them as **NOT RUN**.

After login, use the UI for ordinary setup and review. Browser HTTPS protects
the web session and is required by selected Development review actions; it is
not SSH transport to a managed host. Optional Kubernetes Lifecycle
qualification remains separate from application readiness: the dedicated
automation worker, accepted source, host trust and read-only facts have their
own checks. Initial setup does not publish an approved issuer deployment
receipt or enroll the issuer. The [Kubernetes Lifecycle review
guide](operations/kubernetes-lifecycle-devcontainer-review.md) owns that flow;
the [governed server guide](../deploy/server/README.md) owns Staging/Production
TLS and deployment. Do not reuse the Development certificate or local review
configuration on a governed server target.

### Resume and diagnose the same target

| Observation                                                                         | Safe next step                                                                                                                                                                                                                                                                                        |
| ----------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Existing target is stopped or sealed                                                | Open the original checkout with **Reopen in Container**. Follow the guarded start/unseal prompt with original authorized custody. Do not initialize again.                                                                                                                                            |
| Docker/context, approved digest, or required port is unavailable                    | Correct that prerequisite on the selected target. Leave existing state intact; do not use another web instance or an unverified image.                                                                                                                                                                |
| Initializer or compatibility check stops, or an interrupted transaction is reported | Stop and preserve checkout, containers, volumes and receipts. Record the first non-secret error and phase shown by the installer. Resume only at a boundary the existing lifecycle verifies; incomplete or source-incompatible work needs maintainer review. No ad hoc Compose or bootstrap commands. |
| Port 5443 has no response or certificate validation fails                           | Check the exact Run and Debug profile and private port forwarding. Follow the existing certificate-trust procedure for the selected target. Do not skip verification or reinstall.                                                                                                                    |
| Live returns 200 but Ready returns 503, or Ready succeeds but login fails           | For 503, inspect the selected target's dependency readiness. For login, verify the correct browser target and existing authorized account. Record the failing checkpoint without credentials; do not treat an earlier success as login or lifecycle acceptance.                                       |

### Portable operator trust and storage

The temporary setup operator has local Docker daemon authority. A socket
mount is a privileged trust boundary even without privileged container mode;
use only reviewed trusted source and your own approved local Docker engine.
The operator starts as root only to admit the volume ownership and daemon
socket group, then executes the canonical lifecycle as UID/GID 1000. It
is removed after its operation. The non-interactive observer and disposable
bind probes have no network attachment. Interactive install/start operators
use Docker's default bridge for Docker client registry authentication and
image acquisition; they have no published ports, host network, or additional
capabilities. The trusted operator already holds daemon authority: bridge
access is explicit, not a claim of isolation from the daemon administrator.
No socket mount is granted to the application workspace or application services.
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
no private material or Docker socket is mounted into that child.
The transport accepts only the canonical Compose global prefix and keeps
container command arguments (including PostgreSQL `psql -f`) unchanged.
For a virgin portable target the exact Compose image prebuild runs before
PostgreSQL/Redis startup and before OpenBao initialization. Registry DNS,
authentication or dependency build failures stop before recovery shares are
created. A successful build is not proof of future registry availability. The checkout holds application source, non-secret
runtime configuration and a generated workspace-only Compose model. That
model binds the admitted project, existing network and volumes and excludes
infrastructure service definitions and private infrastructure ENV. Do not
run the base or legacy Compose files directly against a portable project.
Host-specific Compose overrides are not admitted for this candidate.

VS Code consumes the generated workspace-only Compose model with
`runServices` limited to `workspace` and `shutdownAction` set to `none`.
The native host lifecycle owns infrastructure startup and worker admission.
Closing VS Code does not authorize infrastructure shutdown.

The historical `kaori-dev` fixed-project Compose boundary is not the
authority for portable native targets. Do not use plain `docker compose down`
or historical fixed-project Compose commands against these targets.

Reopen inspects the same target; rebuild must reuse the same database,
provider and startup envelopes. Stopped/sealed infrastructure uses the
existing guarded start path and original recovery shares. For an existing
portable target, a clean descendant checkout whose net changes are limited
to `docs/`, `tests/`, `.github/`, `app/templates/`, `app/static/js/`,
`frontend/`, `app/kubernetes/`, `app/artifact_registry/`,
`requirements/base.txt`, `requirements/dev.txt`, `package.json` and
`package-lock.json` may use the same guarded editor start without rewriting
the installed-source receipt. For allowed application changes, the existing
private startup verifies schema, registration and storage, prepares frontend
assets, and recreates application workers before Beat using existing images.
For Python lock updates, the operator first builds only workspace, ten workers
and Beat, then records `portable-editor-rebuild-pending` before stopping Beat
and the application processes. The workspace is recreated and `pip check`
passes before worker and editor admission. Infrastructure containers and
persistent volumes are retained. Frontend lock updates use the existing
frontend asset builder and do not trigger Python image rebuilds. Stop the
debugger and drain jobs before confirming startup. The private
`portable-editor-source` receipt is written only after worker and editor
admission; subsequent non-runtime changes need no worker refresh. It is not
an installation or backup receipt. An interrupted dependency replacement
retains its pending receipt and refuses ordinary reopen; preserve the target
for operator investigation rather than deleting the marker or replaying.
All other paths (including Dockerfile, model/migration, provider, startup and
deployment changes) require a separately reviewed native transition. The
committed `scripts/devcontainer/portable-source-transitions.tsv` permits an
exceptional exact historical same-schema source transition for #6307, and
ordinary descendants of its reviewed anchor only. The reviewed Kubespray
candidate uses a successor anchor rather than broadening ordinary source
paths. Each successor anchor requires a fresh guarded application rebuild;
an editor receipt for an earlier anchor does not suppress it. The original
installation receipt stays unchanged. The operator requires the local Compose, storage
bootstrap and adapter inputs to remain identical, rebuilds the application
images, checks the current database head and runtime role, and verifies
registration plus protected startup material against the original provider
before admitting workers and Beat. The transition never runs a schema upgrade
or initializes a provider. Any interrupted rebuild remains fenced. This is a
bounded review candidate, not arbitrary portable upgrade or recovery support. An already-running
unqualified checkout reports `KAORI_PORTABLE_SOURCE_COMPATIBILITY=UNVERIFIED`;
this is not upgrade admission. Backup, recovery and configuration retain exact-source
admission. Incomplete
transactions fail closed; no implicit schema upgrade or provider init.
Actual first-run, reopen/rebuild, Fontconfig rendering and login require
human UAT. Portable backup/restore and upgrade orchestration are not yet
exposed; do not operate these through historical fixed-project or direct Linux host CLI commands.

### Single editor profile and line endings

**KAORI Development** is the only selectable DevContainer profile.
Historical ENV installations must remain on their exact original source
and state; do not reopen them with this candidate or reset their volumes.
The shared database role/bootstrap contracts remain in use by the native
lifecycle. Historical operational references are retained for evidence and
are not a supported fresh setup path.

Git enforces LF for shell scripts and the extensionless root `kaori` CLI
even with Windows `core.autocrlf=true`. The portable initializer verifies
actual tracked shell bytes before launching the Linux operator. Use a new
exact-source clone rather than modifying installed target files or applying
manual line-ending conversion.

Start **KAORI: Watch Tailwind CSS** manually only after the workspace
reports ready. The native lifecycle admits PostgreSQL, Redis, schema,
admin, all ten workers and Beat before normal debugging. For the browser
review profile, use the HTTPS launch above. A failed or incomplete
transaction must be preserved; do not use fixed-project migration commands.

## Daily workflow

For the native default, use Reopen/Rebuild in Container to manage the workspace; do not run the fixed-project migration or worker commands against it. Runtime schema changes require explicit review under the native lifecycle. Historical migration procedures are not admitted for portable targets.

Python and Jinja changes are visible immediately through the bind-mounted source.
The Flask debugger starts without rebuilding the image. Rebuild the Dev Container
only after changing the Dockerfile or Python dependency files.

Useful VS Code tasks:

- `KAORI: Database Upgrade` — fails closed inside the DevContainer; portable schema upgrade is not yet admitted.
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

KAORI targets **Node 22.23.2** and declares **npm 10.9.9** as the package-manager authority in `package.json`. CI and the frontend-image build explicitly install npm 10.9.9. The default native workspace uses the dedicated development-editor image with Node 22.23.2 and npm 10.9.9. The Dev Container lifecycle deliberately avoids a network-dependent global npm upgrade every time the container is created. `npm ci` installs exactly the committed frontend dependency tree from `package-lock.json`. For intentional lockfile regeneration, use the declared npm 10.9.9 toolchain.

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

The native host lifecycle owns startup and admission of this worker.
Use Reopen/Rebuild in Container through the guarded native lifecycle.
Do not independently start infrastructure services with historical
fixed-project Compose commands.

From the admitted workspace, verify queue and task registration:

```bash
celery --app celery_worker:celery_app inspect active_queues
celery --app celery_worker:celery_app inspect registered
```

Expected evidence includes `registry-security@...` consuming `registry-security` (or the configured queue)
and advertising all Artifact Registry Security orchestration/source/finalization tasks.

## Reports worker

The native host lifecycle starts and admits the dedicated `reports-worker` service before normal workspace debugging. It consumes the queue configured by `REPORTS_CELERY_QUEUE` and identifies itself as `reports@<container-hostname>`. Manual generation, scheduled report dispatch, and generated artifact delivery all use this same queue contract.

For worker lifecycle changes, follow the guarded native host lifecycle
and preserve the admitted target identity. Use
**Dev Containers: Rebuild and Reopen in Container** when applicable.
VS Code manages the workspace projection, not independent worker startup.
Do not run historical fixed-project Compose commands against a portable target.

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

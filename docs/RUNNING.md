# Running KAORI

This document is the canonical entry point for three supported Docker Compose runtime modes:
1. **Local development (Dev Container):** checkout-bound native-first review candidate, protected startup delivery and VS Code debugging. The fixed `kaori-dev` profile remains existing-state legacy only. See [DEVELOPMENT.md](DEVELOPMENT.md).
2. **Local standalone (no Dev Container):** `example/kaori/.env` + `example/kaori/compose.yml` (`kaori-laptop` project, admitted immutable RC image rather than live local source).
3. **Governed server (UAT/production):** `/etc/kaori/{app,secrets,deploy}.env` + generated `/var/lib/kaori/deploy-state/release.env`, merged `compose.production.yml` + `deploy/server/compose.server.yml` (immutable release and backup/migrate/verify flow).

The files and Docker volumes for these modes are intentionally separate. A root development `.env` must never become the source of production credentials.

## Global fresh installation — isolated qualification

The current holding candidate exposes the existing production-equivalent native lifecycle through one fresh, environment-neutral CLI entrypoint. Both Bundled and DBA-managed External PostgreSQL select the same web, ten workers, Beat, authenticated Redis and internal OpenBao architecture. This is isolated qualification, not a supported stable customer distribution.

Run only on a dedicated local rootful Docker qualification host, with exact locally present immutable image digests, a clean exact-source checkout or verified deployment-only bundle, OpenSSL and an unused `kaori-app-uat-*` target. Do not reuse an existing target or run on a live host. Use `./kaori setup --help` for the exact options. For Bundled supply `--postgres-image`; for External supply `--external-postgres-input-dir` instead, containing the DBA-prepared private inputs documented in [database preparation](../deploy/server/secret-store/DATABASE_PREPARATION.md). The command `./kaori install --qualification` delegates to the existing host preparation, preflight, independent recovery proof, native bootstrap, worker-before-Beat admission and doctor. Start, stop, restart and doctor use the same explicit qualification identity. Ordinary activation, restore, upgrade and official release remain fenced.

The global candidate uses the existing protected terminal custody and network-only web contract. Fresh qualification generates a private CA and distinct short-lived service/client certificates by default (`--tls-dir auto`); the root-only CA remains outside service mounts. The isolated native contributor path reuses the same generator. External PostgreSQL retains its independently supplied DBA trust. Explicit approved TLS inputs remain available for engineering qualification; recovery does not automatically regenerate trust. These certificates expire after 14 days (CA: 30 days), and production certificate renewal is not yet qualified. Fresh single-file customer configuration projection is connected; transactional configuration changes, stable distribution, secure browser custody, ordinary native-first Dev Container runtime UAT and actual full-cycle verification remain outstanding; a successful source render is not runtime acceptance.

### Source-less installation qualification

This is an engineering qualification artifact, not a published stable installer. On a clean exact candidate checkout, a maintainer builds a self-contained deployment-only installer (no application Python source, Git metadata, developer environment, generated secrets or image build):

```bash
python3 -I scripts/setup/deployment_bundle.py build /tmp/kaori-install.sh \
  --release "$RELEASE" --image "$KAORI_IMAGE" \
  --postgres-image "$POSTGRES_IMAGE" --redis-image "$REDIS_IMAGE" \
  --provider-image "$OPENBAO_IMAGE"
```

The maintainer supplies reviewed immutable image references (registry/name@sha256:...) and exact release version from the approved candidate artifact evidence. A pinned installer supplies these values to CLI and Web Wizard; explicit conflicting overrides are refused. The host acquires missing selected images only after private administrator confirmation and checks the application revision against the bundle source. External PostgreSQL does not acquire the bundled database image. Omitting all pins is an unbound engineering package only, with manual exact local image inputs and no automatic acquisition.

Transfer the installer and its SHA-256 through independently trusted channels. On a separate disposable supported Linux host with local rootful Docker/Compose, Python 3 and OpenSSL, compare the script's SHA-256 with the independently approved value **before execution**:

```bash
sha256sum kaori-install.sh
sudo bash kaori-install.sh
```

For direct guided qualification from the independently verified pinned local installer, choose CLI or Web:

```bash
sudo bash kaori-install.sh --qualification
sudo bash kaori-install.sh --qualification --web
```

These options do not need a published stable GitHub Release. The CLI asks for a fresh target, HTTPS hostname, administrator email, database profile and optional customer ENV; the Web path must be invoked via sudo from a non-root operator with the existing pinned Jinja2 dependency and local Docker inspection access. Both invoke the same native qualification engine. Use a separate unused target for each profile. An existing byte-identical, intact bundle may be reused for guided qualification; a differing or partial bundle is refused without overwrite. This is not a release-signature bypass for the public installer: local artifacts must be independently approved and their installer SHA-256 verified first.

Type `QUALIFY` in the private terminal to stage the bundle into `/opt/kaori/installers/<source-sha>`. Existing or partial bundles are never overwritten. Without qualification options the installer creates only the deployment assets and required target parent directories, not application services. From a private non-root terminal with the existing pinned Jinja2 dependency and permitted Docker inspection access, run the exact wizard command printed by the installer; CLI usage is available through the printed `kaori setup --help` command. Both modes reuse the native qualification engine. The root-owned manifest is verified against all installed payload files and source identity; image revision, immutable digest, target and independent recovery checks remain mandatory.

This candidate accepts only explicitly isolated global fresh install/preflight/start/stop/restart/doctor. It does not admit upgrade, restore, existing-target adoption, production certificate renewal, public edge activation or stable release publication. Signed stable installer publication, the complete customer configuration lifecycle, renewable production certificates and integrated Docker/first-login UAT remain outstanding. Pinned image acquisition is connected for qualification but actual registry and runtime execution remains unverified.

### Stable release selection — source-less qualification candidate

The maintainer can generate the standalone release selector from the reviewed checkout:

```bash
python3 -I scripts/setup/release_selection.py --build-launcher /tmp/install.sh
```

The selector defaults to GitHub's latest published stable release, or accepts an exact stable version. No release candidate, draft, mutable tag, fallback version or unsigned artifact is admitted. It requires public access to the official GitHub release assets and GHCR package, Python 3 and trusted host Cosign. Verify the launcher itself through an independently trusted maintainer channel before execution.

```bash
bash install.sh --check
bash install.sh --check --version vX.Y.Z
```

These commands perform read-only release selection and cryptographic verification, without staging or starting services. The required GitHub Release assets are the existing schema-v2 `kaori-release-manifest.json`, a release-bound `kaori-install.sh`, and their respective `.sigstore.json` verification bundles. The stable publisher certificate identity, issuer, immutable GHCR digest, accepted RC attestation identities and signed installer description must agree. The stable release SHA and the accepted application source SHA are distinct authorities. The current release workflow does not publish this installer asset set; stable publication remains HOLD.

Only for a dedicated disposable host and an explicitly admitted signed qualification artifact:

```bash
sudo bash install.sh --qualification --version vX.Y.Z
sudo bash install.sh --qualification --web --version vX.Y.Z
```

The verified installer stages the existing deployment bundle and hands off to the native qualification CLI or non-root Web Setup Wizard. The installed engine still enforces target isolation, immutable identity and independent custody. Without `--qualification` it refuses product activation. This does not admit stable customer installation or upgrade; actual registry/signature/runtime execution is still required.

After an actual pinned qualification installation, inspect its committed candidate identity (host administrator, explicit target):

```bash
sudo /opt/kaori/installers/<source-sha>/kaori version --target kaori-app-uat-example
sudo /opt/kaori/installers/<source-sha>/kaori upgrade --check --target kaori-app-uat-example
sudo /opt/kaori/installers/<source-sha>/kaori upgrade --check --target kaori-app-uat-example --version vX.Y.Z
```

The existing native preflight and qualified receipt must agree before the release selector runs. No service is started, no image is pulled for installation, and no database or release receipt is changed. An available newer release is explicitly reported as compatibility not verified; downgrade and same-version identity mismatch are refused. Forward mutation and repeatable source-less rollback remain fenced under #5661/#5659.

### Customer ENV projection — fresh qualification

Global fresh qualification (both PostgreSQL profiles) uses the release-bound root
`.env.production.example` to generate one non-secret product configuration at
`/etc/kaori/targets/<target>/.env` (0600). Existing app/deploy/native/secret
adapter files are installer-owned outputs, not additional customer configuration
files. Capacity defaults use the approved production template. The installer
projects storage paths into the server container and retains fixed internal
ports, service ownership, proxy topology, protected secrets and release identity.

CLI and Web Wizard may optionally select a root-owned, mode-0600 copy of the
exact release template (CLI: `--customer-env /root/customer.env`; wizard:
Customer ENV file). Set `KAORI_PUBLIC_BASE_URL=https://<approved-host>`,
`TRUSTED_HOSTS=<approved-host>,localhost`, `ADMIN_EMAIL=<approved-email>` and
`PROXY_FIX_ENABLED=true` to match the reviewed host inputs. Other fixed adapter
settings and fresh capability fences must remain unchanged. Invalid assignments,
unknown or missing keys, duplicate keys, shell interpolation and conflicting
topology are rejected before target reservation. The file is data, not sourced
shell. Do not put DBA credentials, release identity, provider credentials or
recovery material in it. The existing DBA input custody remains separate.

This is fresh-input projection only: editing the persisted file does not
automatically reconfigure an installed target. Existing transactional
configuration authority, recovery and upgrade checks remain in force.
Actual runtime validation and full product configuration lifecycle remain open.

## Setup Wizard — local review candidate

From the holding branch, run `./kaori setup --web` in a private non-root Linux/WSL host terminal with the existing pinned Jinja2 dependency installed. Open the one-time loopback URL printed by the command. Do not forward the port or share the URL. The wizard runs before the application and does not require its database.

For visual/navigation review, use the current checkout. For actual installation, use a separate clean Linux filesystem checkout with no existing `.env` or `secrets` directory, UID/GID 1000 and local Docker Compose. Choose a unique `kaori-dev-fresh-*` project and an unused loopback application port. The wizard checks prerequisites and hands off to the existing `./kaori install` only after private terminal confirmation. Enter recovery custody and administrator information exclusively in that terminal; never record it. Once the foreground web server is serving, refresh the Ready stage and select Verify readiness. The wizard uses the actual existing `./kaori doctor` exit status; it never infers readiness from form submission. Close with Ctrl+C; preserve partial targets and follow the existing lifecycle runbook rather than retrying or resetting automatically.

The isolated fresh-native path generates independent Redis service authentication, stores the four client URLs in the fifth protected OpenBao startup scope, and checks authenticated PING plus rejected anonymous/wrong-password PING before runtime admission. Redis remains private. New isolated checkpoints carry all five exact scope versions; recovery preparation starts PostgreSQL only, then delivers the original Redis credential before starting Redis. Older four-scope checkpoints must retain their exact original source; no automatic conversion or replay.

This is a local contributor qualification candidate, not the admitted universal customer installer. The contributor wizard still uses its isolated local adapter; the global qualification CLI above is a separate engineering entry to the same production-equivalent runtime for both database profiles. Actual qualification (#5966, #5968, #5967), stable product distribution and secure browser custody remain required. No live deployment or official admission is implied. Use the existing frontend build for current styles; the tracked compiled stylesheet is a review fallback.

## Mode 1 — Local development in VS Code Dev Container

### Native-first default — review candidate

For a fresh unsynced Windows native, WSL, Linux native or macOS clone, open VS Code and choose **KAORI Development → Reopen in Container**. The portable host adapter opens a separate private terminal for first-run custody and administrator setup and reuses the same native lifecycle in a temporary trusted Linux Docker operator. The editor receives only the admitted workspace Compose model, not infrastructure credentials. Once the post-start gate passes, press F5 at localhost:5000. See [DEVELOPMENT.md](DEVELOPMENT.md#first-setup--native-dev-container-review-candidate) for platform requirements. Actual first login, reopen and rebuild require UAT; Linux native and macOS human UAT are deferred. Preserve original installed source and custody; no portable backup/restore or upgrade admission yet.

### Existing ENV profile — legacy only

Do not use the following steps for a new target. They describe the original matching kaori-dev installation and explicit legacy profile.

Read the [environment configuration guide](operations/environment-configuration.md). The following describes the historical ENV-compatible DevContainer mode. For an existing admitted OpenBao runtime, keep `KAORI_DEV_RUNTIME_MODE=openbao` and the generated persistent runtime overlay; never reintroduce legacy credential values. The manual isolated [fresh-native lifecycle](../deploy/server/secret-store/FRESH_INSTALL.md) remains an engineering diagnostic path, not the default contributor workflow. Native backup/restore and explicit upgrade require separate admission.

`.env.example` is the canonical product configuration candidate also consumed by the current contributor initializer. This section describes the DevContainer adapter. The Docker-host
`initializeCommand` automatically creates private root `.env` if it
does not already exist and replaces the placeholder runtime
`DATABASE_URL` with a generated `kaori_runtime` credential. You may
instead copy it before first open to choose your own
`ADMIN_EMAIL`/`ADMIN_USERNAME` and optional development settings:

```bash
# Optional — skip when the host should generate .env from its template.
cp .env.example .env
```

The app `.env` contains non-secret `POSTGRES_DB=kaori`,
`POSTGRES_USER=postgres` (the **image's bootstrap role**, not a Flask
login), `POSTGRES_PORT=5432`, runtime
`DATABASE_URL=postgresql://kaori_runtime:<generated-password>@db:5432/kaori`,
`SECRET_KEY`, `INTEGRATION_CREDENTIAL_KEY`, `ADMIN_*`,
Redis/Celery keys and other existing application/provider settings.
It must **not** contain `POSTGRES_PASSWORD`,
`KAORI_MIGRATOR_PASSWORD`, `KAORI_RUNTIME_PASSWORD`,
`KAORI_DB_MIGRATION_URL`, `PGPASSWORD` or owner URLs.

The first host initialization generates two additional **ignored
repository-local** development files:

- `secrets/devcontainer/postgres-bootstrap.env`, containing
  `POSTGRES_PASSWORD` and `KAORI_RUNTIME_PASSWORD` for the `db`
  service's initial PostgreSQL identity provisioning.
- `secrets/devcontainer/postgres-migrate.env`, containing
  `KAORI_MIGRATOR_PASSWORD` for `db` initdb and the explicit
  one-shot `db-bootstrap`.

`.devcontainer/examples/` holds tracked sample templates, not real
passwords. `/secrets/` is ignored by Git **and Docker build context**.
The initializer checks the actual PGDATA volume before migrating an
existing local app URL: if the database is empty, it backs up `.env`
under ignored `secrets/devcontainer/` and changes only the runtime
connection plus missing development keys. A populated database with
missing/mismatched credentials is a **hard stop**, not a reason to
generate new passwords or clear Docker volumes. Because the full
checkout is bind-mounted, these files are trusted-development
credentials, **not production-grade secrets isolation**.

See [Environment Configuration](deployment/ENVIRONMENT_CONFIGURATION.md)
for exact file ownership, keys, and production boundaries.

### 2. Open the Dev Container

Open the existing Windows checkout directly in **VS Code Windows** and run
**Dev Containers: Rebuild and Reopen in Container**. Docker Desktop must
be running Linux containers; WSL Remote and Windows Python are unnecessary. The Dev Container compose stack starts PostgreSQL, Redis, the workspace, the canonical Celery workers, and Beat under the isolated **`kaori-dev`** Compose project. `shutdownAction` is `none`, so closing VS Code does not tear down the running development services. Docker restart policies bring them back after a Docker Desktop restart unless they were explicitly stopped.

Do not use plain `docker compose down` for the Dev Container. Host-side development lifecycle commands must use both Compose files:

```bash
docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml ps
docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml down --remove-orphans
```

Do not create or use a host `.venv`; the supported Python runtime is inside the container.

### 3. Initialize or upgrade the database

For a virgin development database, the `db-first-run` Compose service
automatically invokes existing `db-bootstrap` after PostgreSQL role
initialization. This is a one-shot, schema-empty-only operation. The web
debugger (F5) can open the normal login page after bootstrap succeeds;
workers and Beat wait for Alembic, immutable-ledger and admin admission.

Existing or partially initialized databases are **never** automatically
migrated or reset. If first bootstrap fails, examine the job logs and the
**Database Setup Required** recovery command from the Windows host:

```bash
docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml logs db-first-run
docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml run --rm db-bootstrap
```

For later development Alembic upgrades, operator action stays explicit:

```bash
docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml \
  run --rm db-bootstrap sh scripts/devcontainer/bootstrap-db.sh --upgrade-only
```

No privileged migrator credentials are supplied to normal Flask/workers/Beat.
The application always uses the restricted `kaori_runtime` `DATABASE_URL`.


### 3a. Existing DevContainer databases and the historical role cutover

For **new** PostgreSQL volumes use [the approved three-role fresh setup](operations/devcontainer-postgres-first-run.md).
For older owner-initialized clusters, the [historical #1405 data-preserving cutover](operations/devcontainer-postgres-runtime-role.md) remains a distinct process.
The old `KAORI_DEV_RUNTIME_DATABASE_URL` switch has been retired from
active DevContainer Compose. Never destroy stored data to fix role grants;
request a reviewed migration/back-up workstream.
### 4. Build or watch frontend assets

For active UI development, **wait until the Dev Container has finished its post-create/post-start frontend bootstrap**, then start **Terminal → Run Task → KAORI: Watch Tailwind CSS**. This task deliberately does **not** run automatically on folder open: a fresh `kaori_node_modules` volume may still be installing Tailwind dependencies when the editor opens. Alternatively, run manually:

```bash
npm run watch-css
```

For a deterministic build:

```bash
npm ci --no-audit --no-fund
npm run build-frontend
npm run verify-frontend
```

The minified stylesheet `app/static/css/output.css` is **generated** and
ignored by Git. Rebuilding it does not change tracked source files. CSS is
created automatically by the DevContainer startup and frontend/functional
quality gates; only edit `frontend/styles.css` and templates. Preserve
pinned vendor files and the local font under their established source-control
rules.

The production Docker build generates CSS in its isolated frontend stage.
A source ZIP created with `scripts/build_source_archive.sh` contains source
only and needs a frontend build before running KAORI. A runtime ZIP created
with `scripts/build_runtime_archive.sh` performs `npm ci`, a complete
frontend build and verification, and checks CSS/vendor files inside the ZIP
before reporting success. Node/npm and its locked dependencies are therefore
required for creating a runtime ZIP, not for running the resulting package.

### 5. Start the web application

Preferred VS Code path: press `F5` and select **KAORI: Flask Debug**.

Equivalent terminal command inside the Dev Container:

```bash
flask --app run:app run --host=0.0.0.0 --port=5000 --debug
```

The development application is served at `http://localhost:5000`.

## Development worker verification

KAORI uses dedicated workers/queues. Confirm the expected workers are visible before testing background operations:

```bash
celery --app celery_worker:celery_app inspect ping
celery --app celery_worker:celery_app inspect active_queues
```

Useful targeted checks include:

```bash
python scripts/verify_celery_topology.py
python scripts/verify_reports_worker_runtime.py
```

Artifact Registry Security uses the dedicated `registry-security-worker`. After worker/topology changes, confirm
that `active_queues` shows `registry-security@...` consuming the configured
`REGISTRY_SECURITY_CELERY_QUEUE`; the inventory worker must not consume Security Sync tasks.


If a worker definition or Python dependency changed, rebuild the Dev Container instead of manually drifting an individual service.

## Mode 2 — Governed server Docker Compose (UAT and production)

The root `.env.production.example` is a **product installation candidate**, not an admitted governed server configuration. Production uses three independent, host-owned configuration authorities plus generated release identity:

```text
deploy/env/app.env.example      -> /etc/kaori/app.env
deploy/env/secrets.env.example  -> /etc/kaori/secrets.env  (mode 0600)
deploy/env/deploy.env.example   -> /etc/kaori/deploy.env
governed release pipeline      -> /var/lib/kaori/deploy-state/release.env
```

The server deploy adapter merges `compose.production.yml` and `deploy/server/compose.server.yml`, injecting the immutable image digest and exact release identity. The governed GitHub deployment workflow owns **pre-migration backup → environment validation → migration → all application workers/Beat → verification**. Do not run `docker compose -f compose.production.yml up` alone: it bypasses the server overlay and split environment contract.

If authentication schema or database connectivity is unavailable during server
startup, the public **Database Setup Required** screen is a **read-only**
readiness/administrator-notification surface (HTTP 503), not an operator CLI.
It intentionally provides no DevContainer commands or production SQL/migration
instructions. Diagnose and recover through the authorized `deploy/server`
process and its logs, using DBA-managed operations where appropriate.
Migration role separation, guarded first-admin provisioning and external
PostgreSQL lifecycle remain tracked under #621/#1439/#1440; do not infer
their completion from the UI.

After deployment, inspect the existing server runtime through its supported verification entry point:

```bash
bash deploy/server/verify.sh
```

See [`deploy/server/README.md`](../deploy/server/README.md) for bootstrap, delivery, verification, and rollback. Public HTTPS reverse-proxy publication is a separate operator boundary.

## Mode 3 — Local standalone Docker Compose (no Dev Container)

Use [`example/kaori/README.md`](../example/kaori/README.md) for an isolated laptop deployment of an **already admitted RC image**. This does not mount local source and does not run Flask/Tailwind development watchers.

```bash
cd example/kaori
cp .env.example .env
# Replace the immutable KAORI_IMAGE and the matching APP_VERSION, APP_BUILD_SHA,
# APP_BUILD_DATE with exact admitted release evidence. Use disposable local credentials.
bash ./run.sh start
bash ./run.sh status
```

The service port is published only on `127.0.0.1:5000` by default; PostgreSQL and Redis remain Docker-network private. The compact worker consumes the canonical queues (including `registry-security`). For Windows PowerShell commands, see the standalone example README. The `reset` command **deletes standalone data volumes** and is never part of routine startup.

## Release verification

For source/release-candidate verification, use the canonical layered commands:

```bash
python scripts/verify_final_release.py
python scripts/verify_final_release.py --all
python scripts/verify_final_release.py --all --runtime
```

Use `--runtime` only when the required runtime services/workers are actually running. A release tag must not be created until the applicable release gate is green.

## Troubleshooting order

When KAORI does not start or a page returns HTTP 500, investigate in this order:

1. application traceback and missing import/template errors;
2. `flask --app run:app db current` and migration head alignment;
3. PostgreSQL/Redis reachability;
4. environment-contract validation;
5. worker queue availability for background operations;
6. targeted domain test/contract;
7. static quality and final release gates.

Do not bypass a failing release verifier by weakening the verifier or skipping the owning test. Fix the runtime, contract, metadata, or documentation at its canonical ownership boundary.

For browser-guided global fresh qualification, run `./kaori setup --web --qualification` from a non-root private host terminal. The loopback wizard gathers non-secret immutable artifact identities, database profile, protected DBA input location (if external), approved internal TLS location, and administrator email. Review the exact sudo command in the terminal and explicitly confirm the target. The same global CLI performs preparation, install and doctor; a successful CLI exit is required for Ready. No credentials, shares or tokens are accepted in browser fields. Customer HTTPS routing and first login still require verification.

# Fresh DevContainer installation with bundled OpenBao (#5574)

Follow the [internal OpenBao access standard](ACCESS_STANDARD.md): initialization
produces five unseal shares and one transient initial root token. Only shares
go to designated custodians; the root is for verified bootstrap and then
retired. Verify separate scoped operator login and service access before
acceptance. Do not solve a missing day-two permission with a new install.

> **Refined target direction (#5723):** see the [canonical configuration ownership architecture](../../../docs/architecture/internal-secret-configuration-bootstrap.md#native-first-target-architecture). Retain existing protected startup delivery and native independent recovery; UI-owned static application credentials default to PostgreSQL encryption. OpenBao remains the authority for governed Secrets & PKI and automation. Current candidate procedures remain unchanged until successor qualification.

Local review/UAT only. This is an explicit isolated fresh target, not a
migration, upgrade, production installer, or authority to remove existing data.
Use the same canonical DevContainer, first-run DB/admin and OpenBao profile
as the ordinary checkout. The existing `kaori-dev` project remains untouched.

## Configuration boundary

Two explicit modes exist. The original `fresh` path remains ENV-compatible for existing lifecycle/recovery qualification. The `fresh-native` candidate (#5629) creates new startup values natively before application schema, with no legacy ENV import. The ordinary fresh Development review candidate now invokes this lifecycle through its host initialization hook; actual UAT and official admission remain required. See the [environment configuration guide](../../../docs/operations/environment-configuration.md).

## Native-first fresh install (#5629, review candidate)

### Guided CLI candidate (#5636)

Run `./kaori install --project kaori-dev-fresh-local --port 5500` from a virgin Linux/WSL checkout in a private, non-recorded interactive terminal. The fresh CLI initializes OpenBao, presents only the five recovery shares on a private terminal for independent custody, and unseals using three shares in memory. The initial root token is passed only through stdin to the startup provisioner and registration bootstrap; it is never displayed or saved. The installer selects the independently provisioned native certificate Proxy, revokes the initial root token after canonical registration, and verifies registration again before starting workers. Native identity and recovery qualification remain pending. Interrupted initial authority handoff requires independent recovery, not a normal token prompt. Existing legacy installations are not silently migrated. Progress and a non-secret summary are displayed; the local web process remains foreground. Use `./kaori status` for inspection, `./kaori doctor` in a second terminal for native status, worker ping, Beat container and HTTP readiness, and `./kaori resume` for an installed boundary. An interrupted initialization with lost transient authority requires independent recovery. Status uses target-scoped Compose inspection. Doctor holds the global lifecycle lock and a shared target lock, verifies the private native registration Proxy using the existing operator job, and stops its owned Proxy before checking workers and HTTP readiness. Foreground web holds a shared target lock; all other lifecycle actions require exclusive access. Doctor refuses pending transactions or existing operator services. Doctor verifies ten unique worker pong replies. Beat container presence is not scheduler execution proof. A failed or interrupted bootstrap attempt must be reviewed; it is never silently rerun. No source switching, automatic reset, unattended trust initialization, or production support. Actual CLI install/UAT is pending.

#The local native installer prepares the Kubespray Ed25519 Transit key and adds
read-only access to its exact metadata path to the existing checkpoint
operator identity. It does not grant signing, key administration, mount
administration, or policy administration to that identity. No second operator
token is needed. Server bootstrap policies are unchanged. This step does not
issue signed deployment evidence or authorize Kubespray execution.

An existing local target must use its approved native OpenBao administrator
or recovery process to reconcile the previous, exact checkpoint policy in
place. Do not reinitialize the store or replace a custom policy. An ordinary
operator token cannot update its own permissions.

## VS Code native editor handoff — preliminary contributor UAT

From a separate clean Linux/WSL filesystem checkout, with a private interactive
terminal and host UID/GID 1000, run:

```bash
./kaori install --project kaori-dev-fresh-editor01 --port 5500 --editor
```

The same guarded native bootstrap and worker admission run, but the CLI exits
after reporting the exact running `EDITOR_WORKSPACE` and `EDITOR_HANDOFF=PASS`.
There is no competing Flask process. Select **Dev Containers: Attach to Running
Container** in VS Code, select the reported workspace, open `/workspace/kaori`,
ensure the Python/debugpy extensions are available, and select the existing
**KAORI: Flask Debug** configuration (F5). Open `http://localhost:5500` and run
`./kaori doctor --project kaori-dev-fresh-editor01` from the original host
checkout while F5 is serving. Perform first login and change the initial password.

Stop the VS Code debugger before invoking lifecycle stop, restart, checkpoint
or upgrade. Restart may be tested with
`./kaori restart --project kaori-dev-fresh-editor01 --editor`; use the original
recovery shares if sealed and reattach/F5. Keep the exact tracked source clean
for these qualification commands; this is not the admitted ordinary contributor
Reopen in Container path and does not prove native default or rebuild behavior.
Do not use a Windows-drive checkout or the fixed primary project for this test.
No Docker socket is added to the application workspace.

### Legacy manual diagnostic procedure (not zero-token install acceptance)

The following lower-level procedure is retained for explicit operator troubleshooting only. It is not a supported fresh installation path; use the guided native Proxy CLI above. Actual native certificate custody and recovery remain unqualified.

Use the same isolated Linux/WSL checkout and distinct project/port described below. Select `fresh-native` rather than `fresh`; do not reuse a populated DB, copied ENV, credentials or provider IDs.

```bash
bash scripts/devcontainer/lifecycle.sh fresh-native kaori-dev-fresh-native01 5500
```

Expected `FRESH_NATIVE_PREINIT=PASS`: only PostgreSQL, Redis and the pinned uninitialized OpenBao are started. The three PostgreSQL role roots and dedicated provider storage/TLS are independent. Application schema, admin and workers are not started. The generated application `.env` contains non-secret behavior and exact initial-version selectors, not the four startup values. The root example contains no secret assignment placeholders; optional credentials are not entered in both places. Native optional activation is separately governed and not yet available as a generic fresh-target UI workflow. Report and Archive use local storage; LDAP and OAuth are not preconfigured. Do not use old provider IDs.

From a protected operator terminal:

```bash
fresh=(bash scripts/devcontainer/fresh-compose.sh kaori-dev-fresh-native01)
"${fresh[@]}" exec secret-store sh
```

### Guided local installer and OpenBao recovery access

For a genuinely new Dev Container target, the guided local installer asks the
designated custodian to choose a dedicated OpenBao recovery password. This is
not the KAORI administrator password. Keep it in approved custody separately
from the five unseal shares. The installer passes bootstrap authority directly
to an isolated operator job in memory, and verifies the recovery account with
three of the five original shares before and after retiring the initial root.
The installer writes its completion receipt only after both checks succeed.
There is no persistent root token and no routine provider token to copy.

This fresh bootstrap step does not modify an existing OpenBao, install an
inventory publisher, or admit SSH/Apply. If a bootstrap step fails, preserve
the target and custody; do not initialize again or replay a partial attempt.
The existing install's lack of recovery credentials is not repaired by
reopening the Dev Container.

Use the native init/unseal and recovery custody procedure in [DEVCONTAINER.md](DEVCONTAINER.md). The installer already copies the approved HCL with declarative `audit "file" "kaori-operator"`, path `/openbao/audit/audit.jsonl` and non-raw logging. Do not run `bao audit enable`: OpenBao 2.7.3 rejects API audit management under this configuration. Canonical bootstrap verifies the exact device automatically; use `bao audit list` only for privileged diagnosis. Independently observe the new cluster UUID; do not paste credentials, root token or unseal shares into tickets or chat. Then exit the provider shell and run:

```bash
bash scripts/devcontainer/lifecycle.sh bootstrap kaori-dev-fresh-native01 "$CLUSTER_ID"
bash scripts/devcontainer/lifecycle.sh resume kaori-dev-fresh-native01
bash scripts/devcontainer/lifecycle.sh web kaori-dev-fresh-native01
```

Bootstrap explicitly confirms the isolated target and uses a hidden transient root prompt to create/verify canonical provider objects and four exact-path initial-write/read policies. Each startup value is created CAS 0 through a separate bounded non-root token; current KV version 1 is independently read back, qualified and delivered as owner-only 0600 envelopes outside the worktree. Scoped tokens are revoked. The restricted PostgreSQL input comes from its new independent role, not application ENV; the one-shot input is removed after provisioning. A separate hidden initial-admin password prompt is used by the guarded virgin schema job. After schema/admin, canonical provider registration reuses its established bootstrap command (second hidden operator prompt); no existing integration ID is assumed. Expected markers `NATIVE_STARTUP_PROVISIONED=PASS`, `FRESH_NATIVE_BOOTSTRAP=PASS`. The same `start`, `resume` and `web` actions support existing native restart; no implicit reinitialization. Change the initial password on first login.

This review candidate has not established native paired backup/restore or explicit upgrade. The old ENV checkpoint/recovery mechanism is deliberately refused for native targets. Do not use it to recover native signing/encryption keys or to change the DB password. On partial provisioning/bootstrap failure preserve the target and inspect; never retry by overwriting KV or dropping data. Actual native init/unseal, first-login, worker/Beat, restart and recovery acceptance remain mandatory. This is not production admission.

## Existing ENV-compatible isolated installer

## Start

From a Linux/WSL host with Docker Compose v2, Git, OpenSSL, UID/GID 1000 and
adequate disk/CPU, select a new checkout on the Linux filesystem, a unique
`kaori-dev-fresh-*` project name, and an unused alternate loopback port.
Compose must support the existing `!override`/`!reset` merge tags (v2.24.4+).
Do not copy existing .env or secrets. For example, from the existing repo:

```bash
git fetch origin kaori/review/staging-uat
git clone --single-branch --branch kaori/review/staging-uat https://github.com/OXY7O/KAORI.git "$HOME/kaori-fresh-01"
cd "$HOME/kaori-fresh-01"
git switch --detach HEAD
bash scripts/devcontainer/lifecycle.sh fresh kaori-dev-fresh-01 5500
```

The isolated installer invokes the existing frontend dependency/asset preparation
and verification through a non-root Node builder before first-run bootstrap.
Only frontend inputs/outputs and the target dependency volume are mounted;
no application ENV, database or OpenBao credentials enter that service.
Generated output.css remains ignored. Generated vendor/font assets are kept
in the private target's frontend directory outside the checkout and mounted
read-only into workspace and workers. The lockfile governs the generated
runtime assets; the committed vendor snapshot requires separate maintainer
reconciliation if it differs. Deployment must never rewrite tracked assets.
Expect FRONTEND_ASSETS=PASS.

The installer refuses reused state, project volumes/networks or existing
local ENV/secrets. It creates an independent PostgreSQL data volume and
host-owned PKI/credential directory under `$HOME/.kaori-dev/fresh/<project>`.
Development CA validity is 30 days and leaf validity 14 days; no automatic
rotation or reuse of existing trust. The storage DSN and database bootstrap
credential are service-only; CA private key never enters a service. The
ordinary three-role bootstrap, fresh OpenBao SQL, verified PostgreSQL TLS,
virgin application schema/admin and pinned OpenBao image are reused.
PostgreSQL and Redis have no host-published ports in this target.
Never enable shell tracing or print the resolved Compose config.

## Inspect and continue

```bash
fresh=(bash scripts/devcontainer/fresh-compose.sh kaori-dev-fresh-01)
"${fresh[@]}" ps -a
"${fresh[@]}" exec workspace flask --app run:app secret-store-status
"${fresh[@]}" exec secret-store sh
```

Expected installer marker: `FRESH_OPENBAO_PREINIT=PASS`. It establishes
uninitialized private OpenBao, dedicated TLS storage and first application
schema/admin, not policy or runtime admission. Native operator init/unseal
with protected recovery custody remains required, as in [DEVCONTAINER.md](DEVCONTAINER.md).
Do not paste key shares or tokens into chat. After native init/unseal, independently observe the native cluster UUID and run:

```bash
bash scripts/devcontainer/lifecycle.sh bootstrap kaori-dev-fresh-01 "$CLUSTER_ID"
bash scripts/devcontainer/lifecycle.sh resume kaori-dev-fresh-01
```

Apply prompts once for transient native root authority (never ENV/argv),
creates only missing reviewed KV v2 mounts, AppRole mounts, four scoped
policies and two roles, verifies readback, and registers the canonical
identity via the existing encryption/audit transaction. It refuses a
conflicting existing resource rather than overwriting it. Run serially
with exclusive operator custody; this is not atomic across provider API
and application DB. A failed attempt can leave newly created provider
objects; inspect them before repeat. An existing matching registration
is verified without new SecretID issuance. Existing manual configuration
may differ from the exact candidate and must not be silently changed.
Registration SecretID and Report AppRole SecretIDs are 24-hour UAT
credentials; rotation and root retirement/recovery remain separate gates.
Do not use an existing integration ID on a fresh DB.

For the first web login, inspect the generated initial admin credential
privately in the new checkout's protected .env. Do not copy it into a ticket.
The generated password must work directly; new bootstrap administrators must
complete the restricted Change Initial Password screen before workspace access.
Existing accounts are unaffected by the additive migration. CLI reset is
explicit recovery, not a first-run step. Fresh web cookies use a project-specific
namespace to avoid collisions between localhost ports. Verify first-login and
old-password rejection on a genuinely virgin target; an upgraded test target
with an existing admin does not prove this gate.
Start the guarded local web process using
`bash scripts/devcontainer/lifecycle.sh web PROJECT` after resume, or attach
VS Code to the already running container for debugging. Do not use Reopen in Container for a manually provisioned isolated checkout; the default native adapter will refuse its existing unrelated configuration. Use a fresh clone for the automatic Dev Container candidate.

## Existing state and failure boundary

On failure the target stays intact for diagnosis; no reset or auto-cleanup.
Use the target-scoped wrapper for ps/logs/exec and named service restart.
The CLI, lifecycle adapter, configuration inspector and Compose wrapper share a read-only native target
identity guard: the target state directory must be operator-owned mode 0700;
checkout, install-mode and web-port receipts must be regular, single-link,
operator-owned mode 0600 files. The checkout must match exactly, the mode
must be native or native-recovery, and the port must be an admitted alternate
loopback port. Refusal precedes Compose dispatch; identity validation does not
establish runtime readiness or authorize recovery. The default fresh VS Code profile selects a separate checkout-bound project; the original fixed kaori-dev deployment remains untouched.
Review any partial first-run before reattempting. The fresh installer is
not a repair tool and refuses repeat execution. Start a new isolated target
with another checkout/project/port to repeat a genuine fresh UAT.
Existing `kaori-dev` activation and recovery remain in DEVCONTAINER.md.
Do not rerun the fresh installer for upgrades or silently discard old volumes.
See [LIFECYCLE.md](LIFECYCLE.md) for explicit existing-state, upgrade and
paired recovery operations using the same isolated target adapter.

Actual fresh host execution, PostgreSQL negative TLS matrix, native init/
unseal, audit, post-unseal bootstrap, restart/recovery, UI and worker checks
remain required. No official CI or staging admission is established by
this candidate.


## Initial administrator replacement acceptance (#5581)

On a genuinely virgin reviewed target, use its generated initial credential
without a CLI reset. The restricted Change Initial Password surface must
appear before any workspace access, including direct protected navigation.
Reject wrong current password, weak/reused replacement and mismatched
confirmation; the bootstrap flag must remain set until the canonical password
transaction and audit commit succeed. Verify successful replacement, old
password rejection, new-password login, light/dark, keyboard focus and
password visibility. Public liveness/readiness probes remain independent of
the restricted browser session. Existing upgraded/recovered accounts are
not retroactively marked. Keep the new password in operator custody, not
Git, screenshots, shell history or issue comments.

### Installer terminology and input validation

Use **Secret Store (Vault server)** for the capability in user-facing progress and summaries, and **OpenBao** for the selected provider, version, native diagnostic commands and product-specific behavior. Do not imply that HashiCorp Vault is the deployed product. First-admin password input explains the canonical Local Database password policy and retries invalid or mismatched input without repeating infrastructure, secret provisioning or schema work. Cancellation or technical failures remain subject to the guarded recovery boundary; never delete a partially installed target to retry a password.

The guided native bootstrap checkpoints schema/grants before administrator input. `kaori resume` accepts this exact source/cluster receipt, verifies schema head, restricted ACL and immutable ledger independently of administrator presence, then creates the first administrator only if no users exist; a verified existing initial admin is preserved. Registration is verified before attempting canonical create-or-compare. Partial provisioning/DDL without a schema receipt remains fail-closed. No generated receipt may be fabricated to bypass admission.

The CLI uses semantic status icons and Violet terminal accents on interactive supported terminals, with textual PASS/FAIL/ACTION/INFO always present. `NO_COLOR` disables ANSI color; redirected output and non-UTF-8 terminals use plain status text. Progress shows the current stage, not fabricated percentage completion; installation handoff does not claim HTTP or browser acceptance before actual readiness checks. Native recovery and password prompts are never captured or decorated.

For a completed native CLI installation, `./kaori start`, `./kaori stop` and `./kaori restart` use the same project selector and guarded lifecycle. Stop foreground web with Ctrl+C first and drain jobs; no volumes are deleted. Restart requires original unseal shares if the Vault server is sealed. These commands are local candidates, not production release commands.


### Local CLI acceptance boundary (#5636)

The already recovered `kaori-dev-fresh-native02` target remains pinned to
its installed source. Do not reinstall it or change its source receipt.
Maintainer evidence confirms all ten named workers and Beat started,
canonical registration ID 1, dedicated schema/TLS, app schema/runtime ACL,
frontend assets and web admission. These are existing native lifecycle
results, not proof of the revised single-command wizard or actual queue
execution.

For the final fresh CLI qualification, use one separate clean checkout of
the reviewed CLI candidate and one unused local project/loopback port.
Run `./kaori install --project NAME --port PORT` in a private terminal,
then `./kaori doctor --project NAME` in a second terminal while web is
serving. After browser acceptance and Ctrl+C, exercise stop/start/restart
on that same target (no reinstall). The CLI retries only read-only provider
status while the service becomes available; existing lifecycle must never
initialize a provider. Existing-state handoff preserves the administrator.
Use original shares for unseal. Retain all existing targets until explicit
cleanup approval. Local executable tests and human acceptance precede CI;
no CI dispatch, staging promotion or production mutation during this review.


### Service diagnostics

Use `./kaori logs --project NAME --service beat --tail 100` for bounded
Compose service output, or select one named worker, workspace, db, redis,
or secret-store. Tail defaults to 100 and accepts 1–1000 lines; no arbitrary
Compose flags or all-project aggregation. Logs require a private terminal
and may contain sensitive data; do not record or share raw output. No
redaction guarantee is implied. The foreground Flask process writes to
its original terminal rather than the Compose workspace container log.
Like status, logs do not acquire the lifecycle writer lock. Doctor uses the guarded diagnostic lifecycle.


### Native paired backup and restore CLI (#5640)

Local candidate only; do not use on the primary DevContainer or production.
On a completed native target, exit foreground Flask, drain jobs and exclude
external writers before `./kaori backup --project SOURCE_PROJECT`. This
captures the private paired checkpoint and leaves the app/Secret Store
stopped with PostgreSQL and Redis running. Keep the checkpoint path and
independent original recovery shares/root custody. Use `./kaori stop` on
the source before restoring, or `./kaori start` if returning it to service.

In a separate clean checkout of the exact checkpoint SHA, choose a new
project and explicit unused port, and use:

    ./kaori restore --project NEW_PROJECT --port NEW_PORT --checkpoint /absolute/private/checkpoint

The wizard preflights the private native manifest before allocating a
target, revalidates at data restore, then guides original-share unseal,
protected re-delivery and restricted database role reconciliation. A
successful restore admits the existing application but leaves workers and
foreground web stopped; after non-secret configuration review, use
`./kaori start --project NEW_PROJECT` and verify original login and doctor.
The original source must remain stopped. No automated replay of partial
recovery, no native initialization, no raw ENV recovery. Retain failed
targets and receipts for diagnosis. This is source implementation pending
local executable tests and consolidated recovery UAT, not CI admission.


### Interrupted recovery: incorrect or empty unseal share

If OpenBao rejects a share (including HTTP 400 for an empty key), do not
repeat `kaori restore`, initialize OpenBao, remove receipts or delete the
target. A successful data restore is retained. Keep the original source
and all same-cluster peers stopped; stay at the exact prepared checkout
and leave the recovery DB/Redis running.

    ./kaori resume --project NEW_PROJECT

The continuation is admitted only after the verified data-restore receipt
and before any material write attempt, or after a completed material
receipt and before any admission write attempt. Enter the original shares
privately when prompted. The existing lifecycle rechecks source, storage,
cluster identity, peer exclusion and receipts. If material or admission
writes were attempted without completion, or infrastructure was stopped,
preserve the target for operator inspection; no automatic retry or reset.
A completed continuation still requires explicit `kaori start`, doctor and
browser verification. Earlier CLI revisions lack this public continuation:
at the exact prepared source, the guarded internal actions
`native-recover-material` then `native-admit-recovery` are available only at
their verified boundaries. Never edit the installed or prepared SHA
receipt to install a newer CLI on a partial recovery.

### Native application upgrade candidate (#5640)

    ./kaori upgrade --project SOURCE_PROJECT --to REVIEWED_DESCENDANT_SHA

Use a clean isolated detached checkout at the recorded installed source.
This is an application/schema upgrade only: changes to the local deployment
contract, provider startup authority, dependencies or existing migration
history are refused. Confirm job drain and original custody; live startup
material equivalence is checked against exact current native KV values
using transient scoped read tokens before quiesced capture. After the
paired checkpoint, the explicit descendant is checked out and the existing
migration-only job runs. Provider unseal with original shares, registration,
schema/runtime ACL and frontend checks precede final source publication.
Workers and web remain stopped; start explicitly after review.

On partial upgrade failure, preserve the marker and checkpoint. Use
`./kaori stop --project SOURCE_PROJECT` to stop the failed target without
deleting anything. Restore the retained checkpoint in a new checkout of
the original source with a unique project and port; never downgrade the
mutated database in place. Native provider image upgrades remain out of
scope. This is a local source candidate; no actual UAT or CI admission.

If the recovery wizard stops after preparation, `./kaori stop --project
NEW_PROJECT` at the exact prepared source stops that partial target without
deleting volumes or resetting its receipts. Review the failure separately;
do not retry restore against an already prepared/mutated target.

### Native registration authority (#5959, #5961)

The fresh candidate uses the private certificate Auto-Auth Proxy, not an
application-managed JWT registration signer. Historical enrollment, cycle,
status, schedule and SecretID recovery commands are retired from the product
CLI and lifecycle adapters. No host schedule or private custody is removed
automatically. Native identity renewal and break-glass recovery remain
unqualified (#5959, #5968). The historical optional reader flag is not a
supported fresh install option; ordinary static Report/Archive credential
configuration remains UI-owned after qualification.

### Rootless normal checkpoint and application upgrade candidate

A fresh native installer provisions an independent operator-only checkpoint signing identity alongside startup material. The signing envelope is delivered only in the private native startup directory (not the individual web/worker mounts); the matching exact version is held in native KV for disaster recovery. Its OpenBao JWT role can read only the admitted startup material paths and cannot read its own signing key, issue credentials or write KV. Initial installation compares all startup values again after root retirement. Ordinary checkpoint, eligible application upgrade and late install verification use a new scoped native JWT token through the existing one-shot compare job. Legacy AppRole targets retain a separately selected operator comparison path; a failed JWT comparison never falls back to it. Exceptional restore still requires independent recovery authority; compare/recovery and actual upgrade UAT remain mandatory.

Under refined authority #5723 / #5727, fresh isolated server setup no longer asks for planned LDAP provider IDs or creates Report/Archive/LDAP candidate signers. Local storage and Local Database authentication remain the fresh-install defaults. Native registration, protected startup material, checkpoint identity and initial root retirement remain unchanged. Existing provisioned native candidate identities and their recovery commands are retained during migration; the earlier planned-ID enrollment procedure is historical. The explicit development `--prepare-optional-readers` option remains compatibility-only, not normal onboarding. Database S3 selectors are qualification-only and rejected by server preflight and production validation until coordinated migration and recovery are admitted.

### Development database bootstrap permissions

The isolated native PostgreSQL image is now built from the local Development
Dockerfile with explicit modes for the public bootstrap assets. A healthy
server requires the application role ownership and dedicated storage/TLS gate;
full storage checks still run afterward. On an interrupted initialization, use a
separate fresh checkout and unused project; do not reuse, reset or automatically
repair the partial volume. See the Development first-run runbook.

### Native Proxy configuration access and interrupted bootstrap (#5629)

The local fresh preparation copies each reviewed non-secret Proxy HCL into
its respective private client identity directory with mode 0600. Ownership
is assigned to the exact OpenBao image identity, then that identity verifies
read access to HCL, CA, certificate and key before infrastructure admission.
The existing read-only scope mount delivers the configuration; no credentials
are exposed to the workspace and no host source permission is weakened.
The comparison and registration retry loops verify that their namespace owner
is running before every attempt and after a failed attempt. A stopped Proxy
fails closed immediately; inspect its logs rather than creating more jobs.
An earlier partially initialized target is not migrated by this change.
The interrupted first root authority handoff cannot be replayed; retain
original recovery shares and the target, and use a distinct virgin target
for fresh UAT. Do not manufacture receipts or reset the original provider.

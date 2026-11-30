# Activate KAORI Internal Secret Store in the existing DevContainer (#5569)

This is the first operator-facing configuration-store delivery. It reuses the
existing `kaori-dev` project, its PostgreSQL service and the canonical OpenBao
2.7.3 profile. It does not start OpenBao automatically or alter the application
database, default startup, deployment credentials, or existing volumes.

For a genuine separate fresh development UAT target, use [FRESH_INSTALL.md](FRESH_INSTALL.md) (#5574). The existing activation path below is not a fresh reset or migration requirement.

## 1. Confirm the target and bootstrap prerequisites

On the **Docker host**, in the KAORI checkout used by the DevContainer:

```bash
docker compose -p kaori-dev -f compose.yml -f .devcontainer/compose.devcontainer.yml ps db workspace
```

Confirm disposable development, backup and recovery custody. Use the reviewed
[database preparation](DATABASE_PREPARATION.md),
[PostgreSQL TLS](POSTGRESQL_TLS.md), and
[image qualification](IMAGE_QUALIFICATION.md) procedures. The existing DevContainer
does not automatically enable PostgreSQL TLS. Stop if TLS, role isolation or
storage verification is not ready; do not disable verification to start OpenBao.
Fresh storage uses the existing prepare/provision SQL under DBA custody;
existing storage uses verify-storage-schema.sql, never fresh provisioning.
PostgreSQL DNS for this project is `db` (certificate SAN must match).
Keep the app database, Redis, seal/unseal, CA, and OpenBao storage authentication
independently recoverable. No reset, `down -v`, or arbitrary schema migration.

Under ignored `secrets/devcontainer/secret-store/`, prepare the service-only
mode-0600 env file (BAO_PG_CONNECTION_URL only), config/openbao.hcl copied from
the approved HCL example, config/tls/server.crt, server.key, ca.crt and
postgres-ca.pem, and a restricted writable audit directory. Confirm access
for the pinned image UID/GID. Do not generate or replace existing trust or
recovery material automatically. The workspace needs the public CA only.

## 2. Start the private service

After image/provenance and PostgreSQL/TLS qualification, from the Docker host
in the same checkout (Bash):

```bash
export KAORI_SECRET_STORE_IMAGE='docker.io/openbao/openbao@sha256:ba4b133eb9586630024e71a617e66f37f29cc3534cdd46a6233e098ceded8dc9'
export KAORI_SECRET_STORE_ENV_FILE="$PWD/secrets/devcontainer/secret-store/secret-store.env"
export KAORI_SECRET_STORE_CONFIG_DIR="$PWD/secrets/devcontainer/secret-store/config"
export KAORI_SECRET_STORE_AUDIT_DIR="$PWD/secrets/devcontainer/secret-store/audit"
compose=(docker compose -p kaori-dev -f compose.yml -f .devcontainer/compose.devcontainer.yml -f secrets/devcontainer/compose.host-overrides.yml -f .devcontainer/compose.secret-store.yml)
"${compose[@]}" --profile operator-bootstrap config --quiet
"${compose[@]}" --profile operator-bootstrap up -d --no-deps secret-store
"${compose[@]}" --profile operator-bootstrap ps secret-store
"${compose[@]}" --profile operator-bootstrap exec secret-store sh
```

Do not run the entire operator-bootstrap profile without a named service
(the existing db-bootstrap also belongs to that profile). No host port
is published. The service is reachable at https://secret-store:8200 only
on the project network. Do not print the resolved Compose config (it may
contain private env values). Stopping only secret-store preserves storage.

In the provider shell:

```bash
export BAO_ADDR=https://secret-store:8200
export BAO_CACERT=/openbao/config/tls/ca.crt
bao status
```

If uninitialized, perform native one-time initialization and independently
held recovery custody in a protected operator terminal. If sealed, use native
interactive `bao operator unseal` with authorized share holders. Never put
unseal shares or root token in commands, files in Git, chat or CI evidence.
Do not initialize an existing store. The approved HCL declares the non-raw
`kaori-operator` file audit device; do not enable it through the API. Canonical
bootstrap verifies the device and configures separately approved KV v2 mounts
and AppRole policies under native operator custody. Retire the bootstrap root token after verified recovery.

## 3. Connect KAORI to the internal provider

In the DevContainer workspace terminal, set non-secret configuration
selectors (persist approved values in the ignored local .env for normal
application startup; do not append duplicate keys or overwrite existing
allowlists):

```bash
export APP_ENV=development
export KAORI_INTERNAL_SECRET_STORE_PROVIDER=openbao
export KAORI_INTERNAL_SECRET_STORE_ENDPOINT=https://secret-store:8200
export INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200
export INTEGRATION_OPENBAO_CA_BUNDLE=/workspace/kaori/secrets/devcontainer/secret-store/config/tls/ca.crt
flask --app run:app secret-store-status
flask --app run:app verify-secret-store
flask --app run:app bootstrap-secret-store --plan
```

Use the independently observed native cluster UUID and exact approved mounts.
For this pilot `kaori-automation` is the proposed KV v2 mount and
`kaori-automation-approle` the proposed auth mount; confirm existing state
before creating either. A separate `kaori-config` KV v2 scope is proposed
for component-specific platform configuration, not a dump of ENV.
Registration uses an independently provisioned scoped AppRole (short-lived
non-root token) and a hidden SecretID prompt. Do not use the same policy
for metadata, configuration writers and worker material readers.

```bash
flask --app run:app qualify-openbao --ownership internal \
  --cluster-id "$CLUSTER_ID" --kv-mount "$KV_MOUNT" \
  --auth-mount "$AUTH_MOUNT" --audit-mount kaori-operator
flask --app run:app register-internal-openbao \
  --cluster-id "$CLUSTER_ID" --auth-mount "$AUTH_MOUNT" --role-id "$ROLE_ID"
```

If already registered, reuse the existing canonical integration ID; do not
register duplicates. Confirm the connection in Integrations → Secrets
Management → Secrets & PKI → OpenBao. Health/registration does not yet admit
general application configuration reads or SSH material.

## 4. Store actual Ansible/Kubespray inventory/configuration

Register/validate source and three non-production host assignments (one
control plane, two workers) in the existing KAORI UI. Select actual canonical
provider and connection IDs, approved non-overlapping Pod and Service CIDRs
and exact KV mount. Obtain the content-addressed data ACL path **before**
requesting the short-lived scoped operator token:

```bash
export KAORI_LOCAL_INVENTORY_PROVIDER_ID="$PROVIDER_ID"
export KAORI_LOCAL_INVENTORY_KV_MOUNT="$KV_MOUNT"
inventory=(flask --app run:app automation-inventory-store
  --connection-id "$CONNECTION_ID" --provider-id "$PROVIDER_ID"
  --cluster-id "$CLUSTER_ID" --mount "$KV_MOUNT"
  --pod-cidr "$POD_CIDR" --service-cidr "$SERVICE_CIDR")
"${inventory[@]}" --plan
```

Plan prints only the exact native data ACL path and expected version;
no token, provider call, raw inventory, receipt or write. Issue a short-lived
non-root operator token with read/create on that exact path (and lookup-self).
Do not grant delete/destroy or broad wildcard material access. Independently
confirm the write intent. Publish once, compare, then parse with the reviewed
pinned ansible-core 2.19.15 installed in the disposable qualification
environment:

```bash
"${inventory[@]}" --publish
"${inventory[@]}"
"${inventory[@]}" --check-ansible
```

Each non-plan invocation prompts for a token without echo. The first
publication uses CAS 0; subsequent exact readback does not overwrite.
The provider owns the versioned document; KAORI owns the canonical host and
source identity and commits only the receipt. No SSH or provisioning.

## 5. Historical configuration cutover order

Historical context only: #5206 owned staged platform consumer migration. For existing admitted native runtime follow persistent delivery; for a new target follow [FRESH_INSTALL.md](FRESH_INSTALL.md). Do not rerun ENV relocation.

Before the accepted migration, First establish explicit Report and Archive
credential ownership (#5532), then scoped typed versioned component
configuration, read/compare, opt-in consumption, recovery and removal of
legacy copies after acceptance. Keep deployment identity, independent
bootstrap/recovery roots and app DB/Redis startup credentials outside
OpenBao during the first increment. Never copy every ENV variable or allow
silent fallback. The initial activation overlay is not a runtime cutover.

## 6. First application ENV relocation: Report storage (#5532)

Follow [REPORT_RUNTIME.md](REPORT_RUNTIME.md) for the admitted canonical local runtime delivery: separate read-only AppRoles, exact versions, independent Archive and native rollback. Historical migration steps are not steady-state procedures.

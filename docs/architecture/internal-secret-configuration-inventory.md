# Internal Secret Store configuration inventory (#5206)

The [internal OpenBao access standard](../../deploy/server/secret-store/ACCESS_STANDARD.md)
defines ownership of configuration, secret material and operational access.
Historical inventory and migration notes below do not override that contract.

> **Refined target direction (#5723):** see the [canonical configuration ownership architecture](internal-secret-configuration-bootstrap.md#native-first-target-architecture). PostgreSQL with the existing encrypted credential boundary is the default for static application credentials, including LDAP/SSO and independent Report/Archive S3 pairs. OpenBao retains platform startup material and governed Secrets & PKI/automation authority. This names-only inventory is historical; current runtime source remains unchanged until qualified migration.

Status: **names-only design proposal**. Baseline `kaori/staging@39d865eacd26b156400ae48159d6b48b451bd373`.
This inventory records assignments declared in tracked example files, not
live ENV, effective values, deployed topology or a migration authorization.
See [bootstrap model](internal-secret-configuration-bootstrap.md) and
[server deployment contract](../../deploy/server/README.md).

## Current authority and exposure

| Source | Declared names | Current owner / delivery boundary | Proposed treatment |
| --- | ---: | --- | --- |
| app.env.example | 221 | Application operator; shared application/worker and one-shot services | Retain declarative configuration, validate typed settings |
| secrets.env.example | 18 | Runtime secret custodian; shared application/worker and Redis/one-shot services | Classify individually below; do not migrate as a bundle |
| deploy.env.example | 11 | Target deployment operator; Compose/deployment selector | Keep independent of OpenBao |
| postgres-admin.env.example | 1 | DBA; PostgreSQL and db-provision | Independent recovery and provisioning |
| postgres-migrate.env.example | 1 | DBA/migration owner; migrate and db-provision | Separate privileged migration identity |
| secret-store.env.example | 1 | Secret Store operator; candidate OpenBao service only | Independent bootstrap root |
| .env.example | 238 | Local development example, not server authority | No automatic production import |

The six split examples declare 253 assignments
(253 unique names). The root example overlaps them and is not a
second production source. Counts exclude comments, generated release.env
and dynamically supplied deployment options. Protected workflow references
are separately recorded below. No live inventory was performed.

The current server Compose adapter sends the shared application and secret
files to web, worker, registry-security-worker, maintenance-worker,
runtime-worker, validation-worker, analytics-worker, reports-worker,
forecasting-worker, resolver-execution-worker, resolver-maintenance-worker
and beat, plus one-shot validation, migration, verification, provisioning
and administrator bootstrap where configured. Redis also receives the
shared secret file. This is an exposure observation, not evidence that
every recipient consumes every variable. Future per-component delivery
must reduce exposure without breaking startup, recovery or existing
release contracts. Validate actual code-level consumption before cutover.

## Runtime secret ownership and migration disposition (historical baseline)

| Name(s) | Intended consumer / owner (review candidate) | Proposed disposition and failure boundary |
| --- | --- | --- |
| SECRET_KEY | Flask application/session signing | Independent recoverable key; migration/rotation needs session impact review |
| INTEGRATION_CREDENTIAL_KEY, INTEGRATION_CREDENTIAL_PREVIOUS_KEYS | Integration encryption/decryption | Retain existing key history until decryption and paired backup/restore prove compatibility; never rotate implicitly |
| DATABASE_URL | Application runtime, workers, DB verification | Independent runtime DB authentication during initial bootstrap; later bounded consumer only after recovery proof |
| REDIS_PASSWORD | Redis service, runtime custodian | Independent service bootstrap root; do not create circular dependency |
| REDIS_URL, CELERY_BROKER_URL, CELERY_RESULT_BACKEND, RATELIMIT_STORAGE_URI | Cache, task transport/results, rate-limit consumers | Treat as potentially credential-bearing URLs; coordinated rotation/connection validation |
| REPORT_S3_ACCESS_KEY_ID, REPORT_S3_SECRET_ACCESS_KEY | Report storage consumer | Future distinct report scope, credential pair atomic |
| ARCHIVE_S3_ACCESS_KEY_ID, ARCHIVE_S3_SECRET_ACCESS_KEY | Archive storage consumer | Future distinct archive scope, credential pair atomic |
| ADMIN_PASSWORD | One-shot administrator bootstrap | Privileged custody, not routine app/worker access; no automatic import |
| KAORI_LDAP_BIND_PASSWORD | Directory authentication | Future directory-specific scope; verify LDAPS and fallback/recovery |
| KAORI_GOOGLE_CLIENT_SECRET, KAORI_GITHUB_CLIENT_SECRET | SSO provider-specific authentication | Separate provider scope, rotation and login regression |
| RESOLVER_TOKEN_SIGNING_KEY | Resolver execution/signing | Separate signing authority; verify active token/rotation lifecycle |
| POSTGRES_PASSWORD | DBA / PostgreSQL / db-provision | Separate independent administrative identity |
| KAORI_DB_MIGRATION_URL | DBA / migrate / db-provision | Independent migrator credentials; not runtime identity |
| BAO_PG_CONNECTION_URL | OpenBao service | Independent restricted storage authentication; cannot reside solely inside OpenBao |

No actual value, hash of a secret, hostname, password, token or credential
material is included. The intended consumers above are review candidates,
not proof of effective access or complete code-level dependency mapping.

## Historical Report storage credential migration precondition (#5532)

Source review at holding commit `4501e73`, without collecting effective
ENV values. Current behavior remains authoritative until independently
approved implementation and consumer UAT.

| Source / consumer | Existing behavior | Migration consequence |
| --- | --- | --- |
| `app/config/default.py` | Archive access key and secret key each independently fall back to the corresponding Report ENV field; Archive bucket, endpoint, region, prefix and addressing also have Report defaults | Moving only the Report pair can silently change Archive credentials; partial Archive overrides can create mixed pairs. Establish explicit Archive ownership first |
| `app/reports/storage/s3.py`, `service.py` | Report builder reads both credential fields from Flask config; readiness, upload, download and verification share the Report backend | One atomic resolved pair must serve all these paths, including web and asynchronous consumers |
| `app/artifact_storage/service.py` | Archive profile reads the effective config pair; durable locators retain non-secret bucket/endpoint/region/prefix, but access uses the current profile credentials | Do not persist credentials in locators; qualify historical archive readback and current Archive write/restore behavior separately |
| `app/artifact_storage/s3.py` | boto3 receives explicit credentials only if both normalized fields are present; otherwise SDK credential resolution applies | Partial pair does not currently fail closed. Preserve explicitly selected legacy SDK semantics until reviewed; provider-owned mode must never enter SDK discovery or fall back to ENV |
| `app/reports/storage/state.py`, `service.py` | Redis and process readiness caches derive identity from effective config, including credentials | New provider-owned generation must invalidate both caches; do not treat cached health as proof that the exact KV version remains current |

### Candidate atomic-source and failure contract

The proposed Report-only source selection is a mutually exclusive, explicit
mode, not a global ENV import. Existing ENV remains the default in this
delivery. A later opt-in must resolve the two Report credential fields as
one exact versioned document through the canonical registered internal
OpenBao identity, TLS and scoped credential contract; reject extra fields,
partial/empty pairs, wrong provider/cluster/namespace/path/version, denied
or expired scope, stale observations, and sealed/unavailable provider.
Do not add a second source of truth or put material in shared config state,
persistent evidence, broker arguments, logs, UI or archive locators.
Concrete mount, identity, selectors and role ACL remain subject to #724
and separate review; this document creates none.

| Scenario | Required future result |
| --- | --- |
| Report remains legacy ENV | Preserve reviewed current behavior; no provider dependency |
| Archive uses Report fallback or partial overrides | Block Report cutover until explicit separately qualified Archive ownership |
| Provider-selected Report exact complete pair | Bounded read-only validation before activation, no mutation or cross-provider fallback |
| Missing/partial/extra/stale/denied provider data | Fail closed; never mix fields or enter ambient boto3 resolution |
| Rotation or source generation changes | Requalify exact version and invalidate both readiness cache layers |
| Provider unavailable or sealed | Deny new provider-dependent S3 operations; no automatic legacy recovery |
| Approved rollback | Stop affected consumers, restore independently recoverable complete legacy pair and approved source ownership, restart/requalify and audit; no indefinite dual write |

Candidate payload-only schema `kaori.secrets.kv2.report_s3_credentials.v1`
uses the existing in-memory material validation pattern. It requires exactly
the schema identifier and complete nonempty printable ASCII access key and
secret fields (candidate maximum lengths 256 and 1024 respectively),
without trimming or ambient credential discovery. The pair is repr-hidden;
this is not encryption or guaranteed memory zeroization. Synthetic negative
fixtures cover missing, partial, malformed, extra and wrong-schema fields
even with legacy ENV present. No provider read, version qualification,
consumer wiring or source selector is added; executable QA pending.
The existing scoped pilot preflight now also verifies this separate
synthetic credential schema (lint, format, typing and regression).
No worker or Report provider access is exercised by these tests.

A synthetic pair fixture, independent provider authorization, Archive
compatibility review, Report worker/web readiness and recovery evidence
must precede any real cutover. Source review only: no changes to current
ENV, SDK selection, runtime code, deployment, provider or actual data.

## Deployment and trust bootstrap

All eleven deploy.env example names remain target-owned:
`KAORI_APP_ENV_FILE`, `KAORI_SECRETS_ENV_FILE`, `KAORI_POSTGRES_ADMIN_ENV_FILE`, `KAORI_POSTGRES_MIGRATION_ENV_FILE`, `KAORI_ACTIVE_RELEASE_ENV_FILE`, `POSTGRES_DB`, `POSTGRES_USER`, `KAORI_BUNDLED_FRESH_BOOTSTRAP`, `KAORI_BUNDLED_SCHEMA_CUTOVER`, `KAORI_POSTGRES_IMAGE`, `KAORI_REDIS_IMAGE`.

The provider-selection and CA settings in app.env stay independently
available before OpenBao starts. Runtime target identity, release digest,
Compose project, trust, backup, recovery and state roots continue to follow
#5093 and the current server adapter. Do not infer isolation from GitHub
Environment name.

The four workflow sources deploy-staging-host.yml, release-image.yml,
environment-credential-preflight.yml and publish-staging-image.yml
reference these protected names (not their values):

- GitHub Secrets: KAORI_DOCKER_REGISTRY_PASSWORD,
  KAORI_DOCKER_REGISTRY_USERNAME, KAORI_HOST_KNOWN_HOSTS,
  KAORI_HOST_SSH_PASSPHRASE, KAORI_HOST_SSH_PRIVATE_KEY.
- GitHub Variables: KAORI_DOCKER_REGISTRY_HOST, KAORI_DOCKER_REGISTRY_IMAGE,
  KAORI_HOST, KAORI_HOST_DEPLOY_ROOT, KAORI_HOST_PORT, KAORI_HOST_USER.

Keep deployment authentication and host trust independent of the service
being deployed. This is a static source inventory, not a claim about
actual GitHub Environment configuration.

## Proposed initial automation scope (review required)

For #5172 only, the candidate mount is `kaori-automation` (KV v2),
candidate AppRole mount `kaori-automation-approle`, root namespace, and
credential path derived from the canonical SecretIdentity UUID:
`ssh/<uuid>`. See #5206 comment 7163465887. No naming acceptance is
implied by this document. Existing SecretProviderRepresentation and
SecretVersionObservation bind exact instance, namespace, mount, path digest
and version; issuer revision and #724 policy remain separate authorities.

Separate metadata observation, write-only onboarding/rotation and
worker-only exact-path read. A provider path ACL does not constrain a
specific KV version; current KAORI grant/issuer/version must independently
admit each use. No broad worker material permission, arbitrary paths,
root credentials, ENV migration or policy writer in this design increment.
Audit delivery and target approval must be verified before a separate
bounded apply implementation.

## Failure and recovery review matrix

| Failure | Required disposition before cutover |
| --- | --- |
| Sealed/unavailable provider | Deny new provider-dependent operations; retain independent bootstrap/recovery |
| Wrong provider/target/TLS/issuer | Reject; no alternate provider or silent fallback |
| Missing/revoked/expired scope or version | Deny; refresh committed evidence under approved workflow |
| Partial secret rotation | Stop affected consumer; independently approved paired rollback, no silent dual-write |
| Lost encryption key history | Block migration; prove restoration/decryption before cutover |
| Database/secret-store recovery mismatch | Restore a reviewed consistent recovery point; validate references and versions |
| Audit failure | Block sensitive operations; retain sanitized failure evidence |

## Exact app.env names (all 221 assignments)

Grouped by existing variable prefix for review, not new authorization
taxonomy. All remain declarative in this phase.

### Other application settings

`APP_ENV`, `KAORI_PUBLIC_BASE_URL`, `TRUSTED_HOSTS`, `RATELIMIT_ENABLED`, `KAORI_LDAP_CA_BUNDLE`, `WAIT_FOR_DB`, `DB_WAIT_ATTEMPTS`, `DB_WAIT_INTERVAL_SECONDS`, `DATA_LIFECYCLE_SCHEDULER_ENABLED`, `ACTIVITY_ARCHIVE_RETENTION_DAYS`, `RUNTIME_OBSERVATION_ARCHIVE_RETENTION_DAYS`, `OBJECT_STORAGE_INVENTORY_USAGE_STATS_MODE`, `CUSTOM_RUNBOOK_AUTHORING_ENABLED`.

### PROXY_FIX

`PROXY_FIX_ENABLED`, `PROXY_FIX_X_FOR`, `PROXY_FIX_X_PROTO`, `PROXY_FIX_X_HOST`, `PROXY_FIX_X_PORT`, `PROXY_FIX_X_PREFIX`.

### CELERY

`CELERY_RESULT_EXPIRES_SECONDS`, `CELERY_VISIBILITY_TIMEOUT_SECONDS`, `CELERY_LOG_LEVEL`, `CELERY_BEAT_LOG_LEVEL`, `CELERY_TIMEZONE`.

### INVENTORY

`INVENTORY_WORKER_CONCURRENCY`, `INVENTORY_WORKER_PREFETCH_MULTIPLIER`, `INVENTORY_MAX_TASKS_PER_CHILD`.

### REGISTRY_SECURITY

`REGISTRY_SECURITY_CELERY_QUEUE`, `REGISTRY_SECURITY_WORKER_CONCURRENCY`, `REGISTRY_SECURITY_WORKER_PREFETCH_MULTIPLIER`, `REGISTRY_SECURITY_MAX_TASKS_PER_CHILD`, `REGISTRY_SECURITY_WORKER_CPU_LIMIT`, `REGISTRY_SECURITY_WORKER_MEMORY_LIMIT`.

### RETENTION

`RETENTION_CELERY_QUEUE`, `RETENTION_RETRY_DELAY_SECONDS`.

### INTEGRATION_VAULT

`INTEGRATION_VAULT_ALLOWED_ORIGINS`, `INTEGRATION_VAULT_CA_BUNDLE`.

### INTEGRATION_OPENBAO

`INTEGRATION_OPENBAO_ALLOWED_ORIGINS`, `INTEGRATION_OPENBAO_CA_BUNDLE`.

### KAORI_INTERNAL_SECRET_STORE

`KAORI_INTERNAL_SECRET_STORE_PROVIDER`, `KAORI_INTERNAL_SECRET_STORE_ENDPOINT`.

### INTEGRATION_VALIDATION

`INTEGRATION_VALIDATION_CELERY_QUEUE`, `INTEGRATION_VALIDATION_LOCK_TTL_SECONDS`, `INTEGRATION_VALIDATION_WORKER_CONCURRENCY`, `INTEGRATION_VALIDATION_MAX_TASKS_PER_CHILD`, `INTEGRATION_VALIDATION_WORKER_CPU_LIMIT`, `INTEGRATION_VALIDATION_WORKER_MEMORY_LIMIT`.

### CLUSTER_SYNC

`CLUSTER_SYNC_LOCK_TTL_SECONDS`, `CLUSTER_SYNC_COMPLETED_TTL_SECONDS`.

### AUTH

`AUTH_LOGIN_RATE_LIMIT`, `AUTH_LOGIN_RATE_LIMIT_MESSAGE`, `AUTH_SSO_RATE_LIMIT`, `AUTH_SSO_RATE_LIMIT_MESSAGE`, `AUTH_SSO_FLOW_TTL_SECONDS`, `AUTH_REMEMBER_ME_DAYS`, `AUTH_ALLOW_SUPER_ADMIN_REMEMBER_ME`, `AUTH_LDAP_ALLOW_PLAINTEXT`.

### KUBERNETES_SECRET_REVEAL

`KUBERNETES_SECRET_REVEAL_ENABLED`, `KUBERNETES_SECRET_REVEAL_RATE_LIMIT`, `KUBERNETES_SECRET_REVEAL_STEP_UP_TTL_SECONDS`, `KUBERNETES_SECRET_REVEAL_WINDOW_SECONDS`, `KUBERNETES_SECRET_REVEAL_MAX_BYTES`, `KUBERNETES_SECRET_REVEAL_APPROVAL_TTL_MINUTES`, `KUBERNETES_SECRET_REVEAL_PENDING_TTL_HOURS`.

### TLS_CERTIFICATE

`TLS_CERTIFICATE_RENEWAL_WINDOW_DAYS`, `TLS_CERTIFICATE_CRITICAL_WINDOW_DAYS`.

### REPORT

`REPORT_SCHEDULE_TIMEZONE`, `REPORT_PDF_CLASSIFICATION`, `REPORT_STORAGE_BACKEND`, `REPORT_LOCAL_STORAGE_DIR`, `REPORT_RENDER_STAGING_DIR`, `REPORT_DOWNLOAD_CACHE_DIR`, `REPORT_S3_BUCKET`, `REPORT_S3_REGION`, `REPORT_S3_ENDPOINT_URL`, `REPORT_S3_PREFIX`, `REPORT_S3_FORCE_PATH_STYLE`, `REPORT_S3_CONNECT_TIMEOUT_SECONDS`, `REPORT_S3_READ_TIMEOUT_SECONDS`, `REPORT_S3_MAX_ATTEMPTS`, `REPORT_STORAGE_STATUS_CACHE_SECONDS`, `REPORT_STORAGE_HEALTH_MONITOR_ENABLED`, `REPORT_STORAGE_HEALTH_INTERVAL_MINUTES`, `REPORT_STORAGE_HEALTH_STALE_SECONDS`, `REPORT_STORAGE_HEALTH_STATE_TTL_SECONDS`, `REPORT_STORAGE_HEALTH_CELERY_QUEUE`, `REPORT_RETENTION_DAYS`, `REPORT_ARCHIVE_RETENTION_DAYS`, `REPORT_ORPHAN_DETECTION_ENABLED`.

### ARCHIVE

`ARCHIVE_DOWNLOAD_CACHE_DIR`, `ARCHIVE_STAGING_DIR`, `ARCHIVE_OBJECT_PREFIX`, `ARCHIVE_PURGE_BATCH_SIZE`, `ARCHIVE_SCHEDULED_DOMAINS`.

### ACTIVITY_RETENTION

`ACTIVITY_RETENTION_ENABLED`, `ACTIVITY_RETENTION_DAYS`, `ACTIVITY_RETENTION_BATCH_SIZE`, `ACTIVITY_RETENTION_PROTECT_UNREVIEWED`, `ACTIVITY_RETENTION_PROTECTED_MAX_DAYS`, `ACTIVITY_RETENTION_SCHEDULE_ENABLED`, `ACTIVITY_RETENTION_SCHEDULE_HOUR`, `ACTIVITY_RETENTION_SCHEDULE_MINUTE`.

### JOB_EXECUTION_RETENTION

`JOB_EXECUTION_RETENTION_ENABLED`, `JOB_EXECUTION_RETENTION_DAYS`, `JOB_EXECUTION_RETENTION_BATCH_SIZE`, `JOB_EXECUTION_RETENTION_SCHEDULE_HOUR`, `JOB_EXECUTION_RETENTION_SCHEDULE_MINUTE`.

### JOB_EXECUTION

`JOB_EXECUTION_ARCHIVE_RETENTION_DAYS`, `JOB_EXECUTION_RUNTIME_RETENTION_DAYS`, `JOB_EXECUTION_VALIDATION_RETENTION_DAYS`, `JOB_EXECUTION_ANALYTICS_RETENTION_DAYS`, `JOB_EXECUTION_FORECASTING_RETENTION_DAYS`, `JOB_EXECUTION_FAILED_RETENTION_DAYS`.

### RUNTIME_OBSERVATION_RETENTION

`RUNTIME_OBSERVATION_RETENTION_ENABLED`, `RUNTIME_OBSERVATION_RETENTION_DAYS`, `RUNTIME_OBSERVATION_RETENTION_BATCH_SIZE`, `RUNTIME_OBSERVATION_RETENTION_SCHEDULE_HOUR`, `RUNTIME_OBSERVATION_RETENTION_SCHEDULE_MINUTE`.

### ANALYTICS_SNAPSHOT_RETENTION

`ANALYTICS_SNAPSHOT_RETENTION_ENABLED`, `ANALYTICS_SNAPSHOT_RETENTION_DAYS`, `ANALYTICS_SNAPSHOT_RETENTION_BATCH_SIZE`, `ANALYTICS_SNAPSHOT_RETENTION_SCHEDULE_HOUR`, `ANALYTICS_SNAPSHOT_RETENTION_SCHEDULE_MINUTE`.

### ANALYTICS

`ANALYTICS_SNAPSHOT_ARCHIVE_RETENTION_DAYS`, `ANALYTICS_CELERY_QUEUE`, `ANALYTICS_TASK_SOFT_TIME_LIMIT_SECONDS`, `ANALYTICS_TASK_HARD_TIME_LIMIT_SECONDS`, `ANALYTICS_TASK_MAX_SOFT_TIME_LIMIT_SECONDS`, `ANALYTICS_DATASET_TIMEOUT_SECONDS`, `ANALYTICS_SOURCE_LOCK_TIMEOUT_SECONDS`, `ANALYTICS_WORKER_CONCURRENCY`, `ANALYTICS_MAX_TASKS_PER_CHILD`, `ANALYTICS_WORKER_CPU_LIMIT`, `ANALYTICS_WORKER_MEMORY_LIMIT`.

### GENERATED_REPORT

`GENERATED_REPORT_RETENTION_ENABLED`, `GENERATED_REPORT_RETENTION_DAYS`, `GENERATED_REPORT_ARCHIVE_RETENTION_DAYS`, `GENERATED_REPORT_RETENTION_BATCH_SIZE`, `GENERATED_REPORT_FAILED_RETENTION_DAYS`, `GENERATED_REPORT_ARCHIVED_RETENTION_DAYS`, `GENERATED_REPORT_RETENTION_SCHEDULE_HOUR`, `GENERATED_REPORT_RETENTION_SCHEDULE_MINUTE`.

### GUNICORN

`GUNICORN_WORKERS`, `GUNICORN_THREADS`, `GUNICORN_TIMEOUT`, `GUNICORN_GRACEFUL_TIMEOUT`, `GUNICORN_KEEPALIVE`, `GUNICORN_LOG_LEVEL`.

### ADMIN

`ADMIN_USERNAME`, `ADMIN_EMAIL`.

### SOURCE_CONTROL

`SOURCE_CONTROL_WEBHOOK_INGRESS_ENABLED`, `SOURCE_CONTROL_WEBHOOK_CONSUMER_ENABLED`.

### INTEGRATION_RUNTIME

`INTEGRATION_RUNTIME_MONITORING_ENABLED`, `INTEGRATION_RUNTIME_MONITORING_INTERVAL_MINUTES`, `INTEGRATION_RUNTIME_CELERY_QUEUE`, `INTEGRATION_RUNTIME_WORKER_CONCURRENCY`, `INTEGRATION_RUNTIME_MAX_TASKS_PER_CHILD`, `INTEGRATION_RUNTIME_WORKER_CPU_LIMIT`, `INTEGRATION_RUNTIME_WORKER_MEMORY_LIMIT`.

### FORECASTING

`FORECASTING_CELERY_QUEUE`, `FORECASTING_TASK_SOFT_TIME_LIMIT_SECONDS`, `FORECASTING_TASK_HARD_TIME_LIMIT_SECONDS`, `FORECASTING_TASK_MAX_SOFT_TIME_LIMIT_SECONDS`, `FORECASTING_DATASET_TIMEOUT_SECONDS`, `FORECASTING_WORKER_CONCURRENCY`, `FORECASTING_MAX_TASKS_PER_CHILD`, `FORECASTING_WORKER_CPU_LIMIT`, `FORECASTING_WORKER_MEMORY_LIMIT`.

### METRICS

`METRICS_SOURCE_ANALYTICS_QUERY_TIMEOUT_SECONDS`, `METRICS_SOURCE_ANALYTICS_RANGE_QUERY_TIMEOUT_SECONDS`, `METRICS_SOURCE_ANALYTICS_QUERY_RETRIES`, `METRICS_SOURCE_ANALYTICS_RETRY_BACKOFF_SECONDS`, `METRICS_RECENT_WINDOW_HOURS`.

### JOB_MAINTENANCE

`JOB_MAINTENANCE_CELERY_QUEUE`, `JOB_MAINTENANCE_WORKER_CONCURRENCY`, `JOB_MAINTENANCE_MAX_TASKS_PER_CHILD`, `JOB_MAINTENANCE_WORKER_CPU_LIMIT`, `JOB_MAINTENANCE_WORKER_MEMORY_LIMIT`.

### JOB

`JOB_POLICY_SCHEDULER_ENABLED`, `JOB_MAX_ACTIVE_PER_USER`, `JOB_MAX_HEAVY_PER_USER`, `JOB_MAX_ACTIVE_PER_RESOURCE`, `JOB_QUEUED_STALE_SECONDS`, `JOB_RUNNING_STALE_SECONDS`, `JOB_RECOVERY_ENABLED`, `JOB_RECOVERY_INTERVAL_MINUTES`.

### ALERT_SIGNAL

`ALERT_SIGNAL_EVALUATION_ENABLED`, `ALERT_SIGNAL_EVALUATION_INTERVAL_MINUTES`, `ALERT_SIGNAL_FRESHNESS_MINUTES`.

### ALERT_INTELLIGENCE

`ALERT_INTELLIGENCE_NOTIFICATION_ENABLED`, `ALERT_INTELLIGENCE_NOTIFICATION_INTERVAL_MINUTES`.

### NOTIFICATION

`NOTIFICATION_DELIVERY_TIMEOUT_SECONDS`, `NOTIFICATION_DELIVERY_MAX_ATTEMPTS`, `NOTIFICATION_NTFY_ALLOWED_ORIGINS`, `NOTIFICATION_NTFY_CA_BUNDLE`, `NOTIFICATION_DELIVERY_RECOVERY_ENABLED`, `NOTIFICATION_DELIVERY_RECOVERY_INTERVAL_MINUTES`, `NOTIFICATION_DELIVERY_RETRY_DELAY_SECONDS`.

### AUTOMATION

`AUTOMATION_EXECUTION_ENABLED`, `AUTOMATION_CANDIDATE_MATERIALIZATION_ENABLED`, `AUTOMATION_CANDIDATE_MATERIALIZATION_INTERVAL_MINUTES`, `AUTOMATION_LIFECYCLE_RECONCILIATION_ENABLED`.

### RESOLVER

`RESOLVER_ENABLED_ACTIONS`, `RESOLVER_KUBERNETES_ALLOWED_NAMESPACES`, `RESOLVER_EXECUTION_CELERY_QUEUE`, `RESOLVER_MAINTENANCE_CELERY_QUEUE`, `RESOLVER_MAINTENANCE_ENABLED`, `RESOLVER_MAINTENANCE_INTERVAL_MINUTES`, `RESOLVER_EXECUTION_WORKER_CONCURRENCY`, `RESOLVER_EXECUTION_MAX_TASKS_PER_CHILD`, `RESOLVER_EXECUTION_WORKER_CPU_LIMIT`, `RESOLVER_EXECUTION_WORKER_MEMORY_LIMIT`, `RESOLVER_MAINTENANCE_WORKER_CONCURRENCY`, `RESOLVER_MAINTENANCE_MAX_TASKS_PER_CHILD`, `RESOLVER_MAINTENANCE_WORKER_CPU_LIMIT`, `RESOLVER_MAINTENANCE_WORKER_MEMORY_LIMIT`.

### REPORTS

`REPORTS_CELERY_QUEUE`, `REPORTS_WORKER_CONCURRENCY`, `REPORTS_MAX_TASKS_PER_CHILD`, `REPORTS_WORKER_CPU_LIMIT`, `REPORTS_WORKER_MEMORY_LIMIT`.

## Root example differences

The following 16 names appear only in the root development
example relative to the six split examples; they are not automatically
admitted to server runtime:
`APP_VERSION`, `APP_BUILD_SHA`, `APP_BUILD_DATE`, `INTEGRATION_HARBOR_ALLOWED_ORIGINS`, `INTEGRATION_HARBOR_CA_BUNDLE`, `POSTGRES_PORT`, `REDIS_PORT`, `WAIT_FOR_SCHEMA`, `ARCHIVE_STORAGE_BACKEND`, `ARCHIVE_LOCAL_STORAGE_DIR`, `ARCHIVE_S3_BUCKET`, `ARCHIVE_S3_REGION`, `ARCHIVE_S3_ENDPOINT_URL`, `ARCHIVE_S3_PREFIX`, `ARCHIVE_S3_FORCE_PATH_STYLE`, `KAORI_AUTOMATION_LOCALHOST_PILOT_ENABLED`.

The following 31 names appear in the split examples but
not the root example; absence from local development does not establish
unused or obsolete status:
`TRUSTED_HOSTS`, `INTEGRATION_VALIDATION_WORKER_CPU_LIMIT`, `INTEGRATION_VALIDATION_WORKER_MEMORY_LIMIT`, `GUNICORN_WORKERS`, `GUNICORN_THREADS`, `GUNICORN_TIMEOUT`, `GUNICORN_GRACEFUL_TIMEOUT`, `GUNICORN_KEEPALIVE`, `GUNICORN_LOG_LEVEL`, `INTEGRATION_RUNTIME_WORKER_CPU_LIMIT`, `INTEGRATION_RUNTIME_WORKER_MEMORY_LIMIT`, `JOB_MAINTENANCE_WORKER_CPU_LIMIT`, `JOB_MAINTENANCE_WORKER_MEMORY_LIMIT`, `RESOLVER_EXECUTION_WORKER_CPU_LIMIT`, `RESOLVER_EXECUTION_WORKER_MEMORY_LIMIT`, `RESOLVER_MAINTENANCE_WORKER_CPU_LIMIT`, `RESOLVER_MAINTENANCE_WORKER_MEMORY_LIMIT`, `REDIS_PASSWORD`, `KAORI_LDAP_BIND_PASSWORD`, `KAORI_APP_ENV_FILE`, `KAORI_SECRETS_ENV_FILE`, `KAORI_POSTGRES_ADMIN_ENV_FILE`, `KAORI_POSTGRES_MIGRATION_ENV_FILE`, `KAORI_ACTIVE_RELEASE_ENV_FILE`, `KAORI_BUNDLED_FRESH_BOOTSTRAP`, `KAORI_BUNDLED_SCHEMA_CUTOVER`, `KAORI_POSTGRES_IMAGE`, `KAORI_REDIS_IMAGE`, `POSTGRES_PASSWORD`, `KAORI_DB_MIGRATION_URL`, `BAO_PG_CONNECTION_URL`.

## Verified code-level dependency observations

Readback at `kaori/staging@e1be7b01223df13ca3690ed0b361f4622bf33ee0`. This is bounded static
source evidence, not a live effective-configuration audit. References
are repository-relative source paths; line positions may move.

| Configuration | Confirmed implementation reference | Migration constraint |
| --- | --- | --- |
| SECRET_KEY | app/config/default.py:116 | Application config loading; session/signing consumers still require full trace |
| INTEGRATION_CREDENTIAL_KEY, INTEGRATION_CREDENTIAL_PREVIOUS_KEYS | app/config/default.py:131-135; app/security/credentials.py:23-30 | Encryption code reads app config or ENV outside application context; preserve key history and verify both contexts |
| DATABASE_URL | app/config/default.py:140; scripts/server_migrate_db.sh:19 | Runtime configuration and migration-only override must remain distinct |
| REDIS_URL, CELERY_BROKER_URL, CELERY_RESULT_BACKEND | app/config/default.py:145-156, 285-286 | Broker and result backend fall back to REDIS_URL when explicit settings are absent; preserve independent effective URLs and coordinate rotation |
| RATELIMIT_STORAGE_URI | app/config/default.py:484-485 | Config declaration confirmed; rate limiter initialization needs further tracing |
| REDIS_PASSWORD | deploy/server/compose.server.yml | Redis command and health check consume the shared secrets file; keep independent service bootstrap |
| REPORT_S3_ACCESS_KEY_ID, REPORT_S3_SECRET_ACCESS_KEY | app/config/default.py:763-764; app/reports/storage/s3.py:81-82 | Report storage uses application config |
| ARCHIVE_S3_ACCESS_KEY_ID, ARCHIVE_S3_SECRET_ACCESS_KEY | app/config/default.py:630-634 | Existing per-field fallback to report credentials; review effective credential pairs before introducing independent archive scope |
| ADMIN_PASSWORD | app/commands/admin.py:72, 130 | Bootstrap and reset paths consume ENV; separate privileged lifecycle, do not change existing behavior here |
| RESOLVER_TOKEN_SIGNING_KEY | app/config/default.py:275; app/integrations/resolver_bootstrap.py:105-107 | Enabled resolver actions require a signing value with minimum length; preserve startup validation and review rotation |
| POSTGRES_PASSWORD | deploy/server/compose.server.yml | Admin env file delivered to PostgreSQL and provisioning; actual image-level consumer outside app |
| KAORI_DB_MIGRATION_URL | scripts/server_migrate_db.sh:9-19 | Explicit foreground migration subprocess override, not general runtime URL |
| BAO_PG_CONNECTION_URL | deploy/server/secret-store/openbao.hcl.example; secret-store.env.example | Candidate provider storage dependency, independent of OpenBao contents; actual pinned provider startup not tested |

The fallback observations are **existing behavior**, not authorization
for new fallback across Secret Store scopes. Before a future cutover,
resolve explicit versus inherited settings, validate complete credential
pairs and establish independently approved rollback. Do not remove or
alter existing fallback in this documentation increment.

LDAP and Google/GitHub SSO ENV names remain inventory entries with
candidate ownership, not verified direct code consumers: the inspected
identity-provider credential/configuration/browser files did not contain
those literal names. Trace canonical registry, database-backed provider
configuration and any compatibility ENV mapping separately; do not infer
that these variables are active or obsolete from this bounded search.
Full dependency mapping (including all 221 application settings),
restart/rotation and runtime proof remain outstanding.

## Remaining acceptance

Review exact consuming code, owners, generation/restart requirements and
protected workflow references beyond this bounded source set. Review
candidate scope names and independently approve policy before implementing
apply. Synthetic fixture and recovery UAT remain mandatory; this document
does not authorize changing any ENV, provider, database or deployment.

## DevContainer implementation update (#5532)

The local-only candidate implements Report credential consumption and explicit operator publish/compare in [REPORT_RUNTIME.md](../../deploy/server/secret-store/REPORT_RUNTIME.md). The preceding baseline remains historical; no actual values were moved by this source change. Other ENV, independent bootstrap and production authority remain unchanged. Human UAT and official admission are pending.

## Next bounded runtime slice: independent Archive S3 (#5609)

Report operator-assisted relocation and rollback were accepted on
2026-11-30 WIB (see [rotation evidence](../../deploy/server/secret-store/REPORT_SECRETID_ROTATION.md)).
The Archive pair remains ENV-owned. The candidate
`kaori.secrets.kv2.archive_s3_credentials.v1` uses the same exact atomic
pair validation bounds as Report, with independent schema and type.
Report and Archive payloads reject each other's schema; this is not
native authorization or proof of independent provider scope.

Archive current and historical S3 reads use the current storage profile
pair through `build_artifact_storage_for_backend`; durable locators
contain only non-secret destination settings. Report's current
`require_archive_independence` guard requires the Archive OS ENV pair
when Archive S3 is relevant. Before any Archive ENV removal, reconcile
that guard without cross-domain credential access or circular lookup.
Trace all Archive retention, recovery and historical read consumers,
including worker queue assignments. Do not resolve provider material
during non-secret locator construction or local-only operations.

The candidate also resolves the independent Archive pair only for actual
Archive S3 backend construction (including historical S3 reads). Non-secret
locators and local operations do not resolve provider material. Historical
bucket, endpoint, region, prefix and addressing-style differences deny before any
credential acquisition; a different target needs separate qualification.

Candidate process selectors: `ARCHIVE_S3_CREDENTIAL_SOURCE=openbao`,
`ARCHIVE_OPENBAO_PROVIDER_ID`, `ARCHIVE_OPENBAO_VERSION`,
`ARCHIVE_OPENBAO_ROLE_ID`, `ARCHIVE_OPENBAO_SECRET_ID_FILE`. Proposed
native scope: `kaori-config/{data,metadata}/archive-storage/s3`, dedicated
`kaori-archive-approle` mount and `kaori-archive-storage-read` policy.
No provider publication, policy creation, Compose activation or actual
migration has occurred. The default ENV behavior remains unchanged.
Report's independence guard now validates an explicit independent Archive
source declaration without retrieving Archive material. This is structural
admission only, not proof of native access or actual Archive readiness.
Do not blank Archive ENV in accepted primary Report consumers before
native Archive verification and complete consumer coverage.
The new provider primitive is extracted from the existing Report contract;
Report delegation/consolidation requires exact existing regression tests.
The actual consumer/queue map and operator publication/compare are pending.

The candidate operator command follows the existing Report workflow:
`flask --app run:app archive-credentials-store --action plan`,
`publish`, `compare`, and `verify-runtime`. Publication reads only the
explicit independent Archive ENV pair, never the inherited Report pair.
Publication is create-only CAS 0 at version 1, with exact readback;
comparison is read-only. Use independently scoped short-lived non-root
tokens (TTL <= 3600s, no default or identity policy). Native policy names
are `kaori-archive-storage-publish` (lookup-self read, exact metadata
read, exact data create/read) and `kaori-archive-storage-compare`
(lookup-self read, exact metadata/data read only). Runtime policy is
separate, with exact metadata/data read and lookup-self read, <=300s TTL.
Verify actual native ACLs and cross-scope denials before use; policy
names alone do not prove native authorization. Tokens are prompted
without echo. Do not create policies or publish against the primary
provider before the scoped candidate and operator procedure are reviewed.
Retain explicit independent Archive ENV for rollback until all Archive
consumers and historical destinations are qualified. No active source
selection or legacy ENV removal is authorized by this candidate.


## Resolver signing key relocation candidate (#5613)

The current bootstrap validates the HMAC key before registering Resolver
actions and before Celery initialization. Worker execution reads the same
Flask configuration key; workflow issuance and consumption accept the key
explicitly and the decision token uses HMAC-SHA256. This is a relocation,
not key rotation or a replacement signing protocol. Do not introduce a
live OpenBao or application DB dependency into that bootstrap boundary.

The candidate independent KV v2 scope is
`kaori-config/{data,metadata}/resolver/token-signing-key`, schema
`kaori.secrets.kv2.resolver_token_signing_key.v1` with exactly
`schema` and `key`. The current effective key must compare exactly;
the legacy ENV loader strips outer whitespace. The new schema accepts
32–4096 printable characters without surrounding whitespace, preserving
the literal effective key rather than deriving or transforming it.

Default ENV mode remains unchanged. Explicit deployment selection
`RESOLVER_TOKEN_SIGNING_KEY_SOURCE=protected-file` requires an absolute
`RESOLVER_SIGNING_KEY_FILE` and pinned `RESOLVER_OPENBAO_VERSION`.
The operator-delivered JSON envelope contains only `version` and
`material` (the exact schema document). No legacy key may be present
in effective app configuration. The process checks the regular file,
effective UID, mode 0600, size, duplicate keys, exact version and payload.
The envelope version is only a local consistency check; it is not native
version or provenance evidence. The deployment must supply a trusted
protected parent directory and read-only mount. Selected mode fails
closed before registry/Celery initialization on any invalid input.
The security material reader owns its sanitized admission error; Resolver
bootstrap translates it to `ResolverError` before registry registration.
The security layer must not depend on Resolver execution contracts.

The resolved key remains in the same process-local Flask configuration,
without changing the HMAC algorithm or token format. This is not memory
zeroization or a live renewal mechanism. Explicit protected-file mode
requires delivery even if no actions are enabled; only select it on
qualified processes. Native scoped pre-delivery and exact comparison,
all issuance/execution call-site mapping, enabled-action topology,
consistent web/worker restart, queued token compatibility and rollback
remain required. Do not print key values, fingerprints or tokens.
No native ACL, KV publication, actual pre-delivery or active mutation
is performed in this candidate. Retain independent recovery custody.


## Integration encryption keyring relocation candidate (#5615)

The canonical `app/security/credentials.py` derives Fernet keys from
the effective current key and ordered, deduplicated previous keys.
`EncryptedText` encrypts new values using the current key and tries the
whole effective keyring on read; the same implementation uses Flask
config in application context and ENV otherwise. Provider registration
and other encrypted ORM reads may require this material before a
registered OpenBao runtime resolver can be used. Do not introduce
provider I/O into encryption/decryption or application bootstrap.

Candidate exact KV v2 scope:
`kaori-config/{data,metadata}/application/integration-credential-keyring`.
Schema `kaori.secrets.kv2.integration_credential_keyring.v1` contains
exactly `schema`, `current` and ordered `previous` (an array, including
an explicit empty array if no history). Qualification preserves the
existing Fernet derivation, requires distinct canonical printable keys
(1–4096 characters, at most 64 previous keys), rejects unsupported
previous-key comma separators and never silently discards material.
These bounds are candidate compatibility gates, not evidence that
every existing deployment already conforms. Compare against the
canonical effective legacy ordering and reject every difference,
including missing or reordered history; do not print values or digests.
Do not strengthen legacy key derivation or rotate as part of relocation.

Synthetic regression fixtures exercise ciphertext created by the
existing algorithm using each historic key and the current key, in both
Flask and non-Flask contexts. This is not actual database decryption
evidence. Explicit protected-file source selection and process startup wiring are
candidate code only, not deployed. Native ACL and exact-version pre-delivery
remain unqualified. Reuse the shared protected startup reader (#5613/#5617);
preserve independent
recovery custody of the entire keyring and pair the native version with
database recovery evidence (#5577). Complete the ORM/CLI/migration/worker
consumer map before cutover. Verify historical ciphertext and paired
restore in isolation; no automatic fallback, destructive key retirement,
ciphertext rewrite or live key rotation. Existing ENV remains authoritative.

Candidate selectors: INTEGRATION_CREDENTIAL_KEY_SOURCE=protected-file,
INTEGRATION_OPENBAO_VERSION and INTEGRATION_KEYRING_FILE. Both effective
legacy key inputs must be absent or empty. App startup admits the complete
keyring before extension initialization and retains a repr-hidden snapshot
in app.extensions. Non-Flask consumers read the pinned protected envelope
on demand. Require immutable read-only deployment delivery across all
consumers; the shared reader's 32768-byte envelope bound is an additional
compatibility gate. No provider requests or new key derivation at startup.
Unknown sources and missing snapshots fail closed. This is not native
provenance evidence or memory zeroization.


## Flask signing key relocation candidate (#5617)

The application factory loads the literal Flask SECRET_KEY before extension
initialization. Session and remember-cookie signatures depend on that key;
server-owned session generations, expiry and provider revocation remain
independent admission checks. Relocation is not rotation, session renewal
or a change to signing algorithms. Complete signed-proof and CSRF call-site
inventory is still required before activation.

Candidate KV v2 scope:
`kaori-config/{data,metadata}/application/flask-signing-key`.
Schema `kaori.secrets.kv2.flask_signing_key.v1` contains exactly
`schema` and `key`. Selected protected-file mode requires 32–4096
printable characters, not all whitespace; literal surrounding whitespace
is preserved because legacy Flask ENV is not trimmed. Length is a
compatibility gate, not an entropy measurement. Legacy ENV and the
existing development/test defaults remain unchanged in ENV mode.

Use explicit `SECRET_KEY_SOURCE=protected-file`,
`FLASK_OPENBAO_VERSION` and `FLASK_SIGNING_KEY_FILE` only after native
pre-delivery qualification. The shared protected startup reader checks
an absolute regular file, owner UID, mode 0600, bounded JSON, duplicate
fields and matching envelope version. The selected source rejects a
nonempty effective legacy key; the legacy default is suppressed only
outside ENV mode. TestingConfig's independent test key is not silently
overridden. No provider requests occur at app initialization.
A matching local envelope version does not prove native provenance.
Protected parent and read-only mount are deployment admission gates.

Synthetic tests cover cross-instance Flask session signatures, remember
cookies and generic signed proof compatibility. These do not qualify
actual KAORI session replay, CSRF, provider onboarding proof or recovery.
Perform exact material comparison without logging secret or digest,
native scoped publication/pre-delivery, complete process mapping,
coordinated restart and actual Local Database break-glass, session and
signed-proof regression. Retain independent recovery custody; never
enable key fallback or retire legacy material before separate acceptance.
Shared startup helper is identical in #5614 and #5618 candidates;
consolidate and validate both drafts before merging.


## PostgreSQL and Redis client startup delivery candidate (#5620)

Preserve the dedicated restricted `kaori_runtime` login, independent
migrator and administrator roles (#1427/#1528/#5577). Runtime client
connection material is not native database/Redis server configuration.
The independent OpenBao PostgreSQL storage DSN, administrator/bootstrap
credentials, migration identity, service authentication roots and
recovery custody must remain independently recoverable. Do not place
their only copy inside OpenBao. Never rotate passwords in this relocation.

Two separate candidate KV v2 scopes:
`kaori-config/{data,metadata}/application/postgresql-runtime` with
schema `kaori.secrets.kv2.postgresql_runtime_connection.v1` and literal
`DATABASE_URL`; and
`kaori-config/{data,metadata}/application/redis-clients` with schema
`kaori.secrets.kv2.redis_client_connections.v1` and all four effective
`REDIS_URL`, `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`,
`RATELIMIT_STORAGE_URI` values. Preserve exact URI bytes and database
indices; compare legacy effective values, not merely host/password.
The Redis candidate permits explicit null REDIS_URL and memory:// for
limiter only; development unauthenticated URLs need not be secret.
The initial URL admission is intentionally bounded; unsupported
drivers/query parameters and privileged DB users deny, not silently
transform. No connection test or native ACL proof is implied.

Candidate deployment selectors:
DATABASE_URL_SOURCE=protected-file, DATABASE_OPENBAO_VERSION,
DATABASE_MATERIAL_FILE; REDIS_CONNECTION_SOURCE=protected-file,
REDIS_OPENBAO_VERSION, REDIS_MATERIAL_FILE. ENV remains default.
Selected inputs must be empty in effective application configuration,
including the nested CELERY broker/backend. Protected material is read
before extensions initialize. Both selected scopes must qualify before
any update; nested Celery settings are copied rather than mutating the
class-level dictionary. No provider network call at startup. The
initial selection is development-only and denies TestingConfig and
production, pending the complete deployment contract.

Current DevContainer Compose injects DATABASE_URL and Redis URLs
explicitly; PostgreSQL bootstrap/migration and other pre-start scripts
consume ENV directly. Current server boundary scripts similarly read
DATABASE_URL and separate KAORI_DB_MIGRATION_URL; Redis server receives
shared secrets.env and its own password is a service bootstrap root.
These are remaining blockers, not migrated by Flask configuration
wiring. Before activation, complete consumer inventory, guarded
pre-start and health/migration delivery, per-service exposure reduction,
native publication and provenance, coherent restart, least-privilege
database admission, Celery queue/broker/result and rate-limit regression,
paired restore and rollback. Do not blank DATABASE_URL in existing
Compose or enable either selector yet. Preserve first-run behavior
and the independently held emergency recovery envelope.


## Native startup publication and protected pre-delivery (#5622)

The local operator command `startup-credentials-store` supports exactly
five scopes: flask-signing, integration-keyring, resolver-signing,
postgresql-runtime and redis-clients. For each, `--action plan` prints
only the existing data/metadata paths, exact policy names and delivery
selectors. Native operations require explicit registered internal
provider ID and version. Existing ENV mode must still be selected for
the requested scope, so the command compares actual effective legacy
configuration, including normalized key history and nested Celery
consistency. An unset/weak signing key or unsupported connection
contract denies; never invent replacement material during relocation.

Separate per-scope `kaori-startup-<scope>-publish` and
`kaori-startup-<scope>-compare` operator policies must be independently
verified natively. Both allow lookup-self and exact data/metadata read;
only publish may create at that single data path. No wildcard, list,
delete, destroy, metadata mutation, root, or identity-policy inheritance.
Use short-lived non-root tokens (remaining TTL <=3600 seconds), prompted
without echo. Policy-name checks do not prove native ACL contents.
Publication uses CAS 0 only when metadata is absent and version is 1;
otherwise it compares the exact current version without overwriting.
The shared reader rechecks cluster and current-version metadata before
and after fetch. Existing different material, stale version, wrong
policy, or changed effective source denies. No key or URI digest is printed.

`--action stage` uses the compare-only policy, performs exact legacy
equivalence again and creates a new private directory under /tmp with
one owner-only 0600 envelope, verified by the shared startup reader.
The directory is transient operator staging, not durable recovery custody
or container mount delivery. Only the path is printed. Never print,
cat, commit, or transfer through logs the envelope itself. Arrange
independently protected recovery custody and qualified per-consumer
read-only mounts before activating selectors; clean up transient copies
under explicit custody after acceptance. If publication succeeds but
staging or later verification fails, preserve the native version and
review/compare rather than overwriting it. No automatic mutation retry,
root-token use in app, or provider I/O during startup is introduced.
Actual native policy creation and token issuance remain operator-owned.
This is development-only first relocation, not post-cutover refresh
or an independent recovery mechanism; retain native CLI recovery.
Archive and identity provider scope/lifecycle admission remains separate.


### Archive persistent delivery admission (#5609)

Operator evidence: independent native publication and exact comparison at
version 1, native AppRole read, S3 head_bucket, existing Report read, temporary
file cleanup and probe SecretID destruction all passed. No persistent
runtime switch is implied. The temporary .devcontainer/compose.archive-openbao.yml
overlay appends after the accepted Report overlay, preserves its CA and scope,
and targets workspace and maintenance-worker only (actual maintenance routing
confirmed). Distinct 24h Archive SecretIDs, 5m batch tokens, owner-only 0600
files outside worktree, private accessor/expiry receipts and independent issuer
authority follow the accepted Report pattern. No new Report-worker Archive
material grant: its structural independence dependency and legacy pair remain
transitional until the remaining direct consumer audit and final retirement.
Do not remove shared legacy inputs yet. Qualify exact source checkpoint,
full native host Compose model, actual consumer UID, drained selective
recreation, native reads, Report regression, historical archive verification/
download and rollback before acceptance. Do not reset or recreate DB/Redis.
Consolidate the temporary overlay and retire migration-only tooling under #5624.


### Coordinated DevContainer runtime cutover (#5626)

All seven identified application scopes have operator publication and comparison
evidence; only Report was persistently active at this checkpoint. The temporary
startup overlay appends after Report and Archive overlays, scopes LDAP ID 1 to
workspace, and selects four qualified protected startup envelopes across the
workspace, ten workers and Beat. Process-only loading prevents a second dotenv
read. Existing PostgreSQL wait/schema gate reads the same pinned protected
runtime envelope without exporting its URI; independent migration/bootstrap
jobs retain their existing source and are not recreated. Existing mandatory
Compose interpolation remains transitional until #5624. No database role,
schema, password, Redis or OpenBao storage mutation. Do not activate before
actual consumer UID/mount, source checkpoint, native expiry, drain, isolated
startup and LDAP bind qualification. Staged files are protected deployment
copies, not a native refresh/recovery system; independent recovery and durable
version-aware delivery remain required. Redis URLs are unauthenticated in
this development environment and are not migrated as secrets. Google/GitHub
absent; ADMIN_PASSWORD is bootstrap-only and must be retired from steady-state
consumers after acceptance. No production admission.


### Steady-state DevContainer delivery (#5624)

Consolidated runtime cutover and maintainer Human UAT 7/7 accepted at
356acf4fc. The canonical opt-in compose.openbao.yml combines the three
temporary overlays, pins explicit startup KV versions, blanks retired
application secret ENV inputs for all twelve normal services, and grants
only the previously admitted Report (three), Archive (two) and LDAP (one)
SecretID mounts. Report-only worker gets structural Archive declaration,
not Archive material. The first-run and operator bootstrap jobs remain
outside the normal runtime overlay. Native OpenBao and independent database
bootstrap/migration authorities are unchanged. Legacy overlays remain
available only until verified rollback/recovery and final retirement.

Before removing shared .env inputs or migration-only commands, prove
independent native read and recovery of all four startup envelopes without
Flask/database registration, qualify recovered files, and validate the
canonical Compose model and actual worker/Beat re-admission. The existing
DevContainer initializeCommand still requires legacy database/signing/
encryption/admin inputs for populated data; reconcile this supported startup
and independent bootstrap path before deleting the shared legacy values.
Explicit Compose restart and VS Code automatic Reopen/Rebuild admission
are distinct. Do not infer native SecretID expiry, unattended rotation,
identity-provider revision lifecycle or recovery from a successful login.

### Persistent local activation

Set `KAORI_DEV_RUNTIME_MODE=openbao` in the ignored root `.env` together with the canonical overlay's non-secret selectors and protected host paths. The existing Docker initializeCommand generates the ignored `secrets/devcontainer/compose.runtime-overrides.yml` from the tracked canonical overlay; the DevContainer includes it after host overrides. No generated copy is committed. The mode requires an existing PostgreSQL volume and existing independently scoped bootstrap/migrator files. It does not regenerate legacy application secrets; missing mode on an already native generated overlay fails closed. Normal native services use protected files, `db-first-run` performs existing-schema inspection with protected DB material and refuses virgin native bootstrap, and `db-bootstrap` requires explicit `--upgrade-only` in native mode. Alembic alone uses the scoped migrator URL in its subprocess, then application steps use protected runtime delivery. Fresh legacy development provisioning remains independent until a new-install native provisioning contract is admitted. No production behavior is admitted by this work. Actual Windows initializeCommand, session-independent model and DevContainer restart are required before legacy ENV retirement.

### #5624 — retirement of one-time migration tooling

The preceding relocation sections are historical design/evidence, not executable operating procedures. Native runtime lifecycle, independent recovery and persistent configuration admission were accepted on 2026-11-30. The startup ENV publication/compare/stage CLI and module, Report/Archive ENV publication/compare functions/actions and their migration-only tests, three transitional Compose overlays and Report-only DevContainer profile are retired. Read-only runtime verification remains. Fresh legacy development provisioning and separately governed production paths are not silently converted. Native rollback now uses an independently valid protected generation with canonical delivery; never check out the Windows-incompatible predecessor or restore retired ENV credentials. Actual clean-session DevContainer restart and local ENV/policy retirement require evidence; explicit upgrade and fresh native install remain separately qualified.

### Native authority after local retirement (2026-11-30)

Actual operator evidence: 13 legacy application ENV entries removed, 164 targeted tests passed, persistent Compose recreation and runtime qualification passed (10 workers, 15 running containers, independent PostgreSQL/Redis/OpenBao preserved). The two identified residual local ENV files were removed; independent PostgreSQL bootstrap and migrator files remain. Local deletion is not proof of erasure from external synchronization or backup history. All six one-time compare policies (Archive, LDAP and four startup scopes) were deleted. The seven existing exact-path publish policies are retained solely as independently authorized initial native provisioning authorities: lookup-self and metadata read, data create/read, no update/delete/destroy or wildcard. They are not runtime grants, migration procedures or existing-version rotation authorities. Do not broaden them to rotate an existing value; separate scoped native rotation admission, CAS and consumer requalification are required. Preserve native read, SecretID issuance/recovery/retirement, expiry lookup, registration and unrelated Kubespray authority. Issue short-lived operator credentials only for the approved operation; never distribute root tokens to application consumers. Actual VS Code debug smoke and automatic Reopen/Rebuild remain distinct from the accepted explicit persistent Compose recreation. Production, fresh native installation, explicit upgrade and unattended rotation remain outside this acceptance.

#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_ASSIGNMENT = re.compile(r'^\s*#?\s*([A-Z][A-Z0-9_]*)=')
ACTIVE_ENV_ASSIGNMENT = re.compile(r'^([A-Z][A-Z0-9_]*)=')
ENV_ACCESS = re.compile(
    r'(?:os\.getenv|os\.environ\.get|environ\.get|_env_str|_env_int|_env_bool|'
    r"_env_optional_str|_bounded_env_int|_bounded_int|_env_csv)\(\s*['\"]([A-Z][A-Z0-9_]*)['\"](?=\s*[,\)])"
)
COMPOSE_ENV = re.compile(r'\$\$?\{([A-Z][A-Z0-9_]*)(?::[-+?][^}]*)?\}')

APP_TEMPLATE = 'deploy/env/app.env.example'
SECRETS_TEMPLATE = 'deploy/env/secrets.env.example'
DEPLOY_TEMPLATE = 'deploy/env/deploy.env.example'
RC_EXAMPLE_TEMPLATE = 'example/kaori/.env.example'
RC_EXAMPLE_COMPOSE = 'example/kaori/compose.yml'
PRODUCT_CAPACITY_TEMPLATE = '.env.production.example'
PERSISTENT_PRODUCTION_TEMPLATES = (APP_TEMPLATE, SECRETS_TEMPLATE, DEPLOY_TEMPLATE)
RELEASE_KEYS = {'KAORI_IMAGE', 'APP_VERSION', 'APP_BUILD_SHA', 'APP_BUILD_DATE'}
# Existing adapters still own these process variables. Neither public
# product example may expose them; this is not an exemption for unknown keys.
PRODUCT_ADAPTER_OWNED_KEYS = {
    'APP_ENV',
    'REDIS_URL',
    'CELERY_BROKER_URL',
    'CELERY_RESULT_BACKEND',
    'RATELIMIT_STORAGE_URI',
    'KAORI_AUTOMATION_LOCALHOST_PILOT_ENABLED',
}
PRODUCT_CAPACITY_KEYS = {'INVENTORY_WORKER_CONCURRENCY', 'REPORTS_WORKER_CONCURRENCY'}
# These exact names have a mode-specific authority, not a public template input.
# The existing runtime and compatibility contracts remain in force until admission.
OWNERSHIP_GUIDE = 'docs/operations/environment-configuration.md'
NATIVE_STARTUP_TEMPLATE = 'deploy/env/native-startup.env.example'
DEV_GENERATED_KEYS = {
    'ADMIN_PASSWORD',
    'DATABASE_URL',
    'INTEGRATION_CREDENTIAL_KEY',
    'SECRET_KEY',
}
LEGACY_STARTUP_KEYS = {
    'INTEGRATION_CREDENTIAL_PREVIOUS_KEYS',
    'RESOLVER_TOKEN_SIGNING_KEY',
}
LEGACY_STATIC_CREDENTIAL_KEYS = {
    'ARCHIVE_S3_ACCESS_KEY_ID',
    'ARCHIVE_S3_SECRET_ACCESS_KEY',
    'KAORI_GITHUB_CLIENT_SECRET',
    'KAORI_GOOGLE_CLIENT_SECRET',
    'KAORI_LDAP_BIND_PASSWORD',
    'REPORT_S3_ACCESS_KEY_ID',
    'REPORT_S3_SECRET_ACCESS_KEY',
}
LEGACY_STORAGE_SELECTOR_KEYS = {
    'ARCHIVE_LOCAL_STORAGE_DIR',
    'ARCHIVE_STORAGE_BACKEND',
    'REPORT_LOCAL_STORAGE_DIR',
    'REPORT_STORAGE_BACKEND',
}
LEGACY_STORAGE_TARGET_KEYS = {
    'ARCHIVE_S3_BUCKET',
    'ARCHIVE_S3_CA_BUNDLE',
    'ARCHIVE_S3_CREDENTIAL_SOURCE',
    'ARCHIVE_S3_DATABASE_REVISION',
    'ARCHIVE_S3_ENDPOINT_URL',
    'ARCHIVE_S3_FORCE_PATH_STYLE',
    'ARCHIVE_S3_PREFIX',
    'ARCHIVE_S3_REGION',
    'REPORT_S3_BUCKET',
    'REPORT_S3_CA_BUNDLE',
    'REPORT_S3_CREDENTIAL_SOURCE',
    'REPORT_S3_DATABASE_REVISION',
    'REPORT_S3_ENDPOINT_URL',
    'REPORT_S3_FORCE_PATH_STYLE',
    'REPORT_S3_PREFIX',
    'REPORT_S3_REGION',
}
NATIVE_STARTUP_KEYS = {
    'DATABASE_MATERIAL_FILE',
    'DATABASE_OPENBAO_VERSION',
    'DATABASE_URL_SOURCE',
    'FLASK_OPENBAO_VERSION',
    'FLASK_SIGNING_KEY_FILE',
    'FLASK_SKIP_DOTENV',
    'INTEGRATION_CREDENTIAL_KEY_SOURCE',
    'INTEGRATION_KEYRING_FILE',
    'INTEGRATION_OPENBAO_VERSION',
    'KAORI_CONFIG_ENV_MODE',
    'REDIS_CONNECTION_SOURCE',
    'REDIS_MATERIAL_FILE',
    'REDIS_OPENBAO_VERSION',
    'RESOLVER_OPENBAO_VERSION',
    'RESOLVER_SIGNING_KEY_FILE',
    'RESOLVER_TOKEN_SIGNING_KEY_SOURCE',
    'SECRET_KEY_SOURCE',
}
NATIVE_STORAGE_KEYS = {
    'ARCHIVE_OPENBAO_PROVIDER_ID',
    'ARCHIVE_OPENBAO_ROLE_ID',
    'ARCHIVE_OPENBAO_SECRET_ID_FILE',
    'ARCHIVE_OPENBAO_VERSION',
    'KAORI_ARCHIVE_NATIVE_ACTIVE',
    'KAORI_ARCHIVE_NATIVE_CANDIDATE',
    'KAORI_ARCHIVE_NATIVE_CLUSTER_ID',
    'KAORI_ARCHIVE_NATIVE_CONSUMER',
    'KAORI_ARCHIVE_NATIVE_S3_CA',
    'KAORI_REPORT_NATIVE_ACTIVE',
    'KAORI_REPORT_NATIVE_CANDIDATE',
    'KAORI_REPORT_NATIVE_CLUSTER_ID',
    'KAORI_REPORT_NATIVE_CONSUMER',
    'KAORI_REPORT_NATIVE_S3_CA',
    'REPORT_OPENBAO_PROVIDER_ID',
    'REPORT_OPENBAO_ROLE_ID',
    'REPORT_OPENBAO_SECRET_ID_FILE',
    'REPORT_OPENBAO_VERSION',
}
ISOLATED_PROFILE_KEYS = {
    'AWS_CA_BUNDLE',
    'KAORI_DEV_SESSION_NAMESPACE',
    'KAORI_LDAP_NATIVE_CANDIDATE',
    'KAORI_LDAP_NATIVE_CLUSTER_ID',
    'KAORI_LDAP_NATIVE_OPERATOR',
    'KAORI_LDAP_NATIVE_PROVIDER_ID',
    'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW',
    'KAORI_LOCAL_INVENTORY_KV_MOUNT',
    'KAORI_LOCAL_INVENTORY_PROVIDER_ID',
    'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT',
    'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT',
    'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID',
    'KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW',
    'KAORI_LOCAL_REMOTE_REVIEW_SOURCE',
    'KAORI_LOCAL_REMOTE_REVIEW_WORKER',
    'KAORI_REGISTRATION_WORKLOAD_CANDIDATE',
    'KAORI_SERVER_NATIVE_TARGET',
}
INSTALLER_SELECTION_KEYS = {
    'KAORI_DEV_RUNTIME_MODE',
    'KAORI_POSTGRES_DEPLOYMENT_PROFILE',
    'KAORI_INTERNAL_SECRET_STORE_ENDPOINT',
    'KAORI_INTERNAL_SECRET_STORE_PROVIDER',
}
SCOPED_PROVIDER_CA_KEYS = {
    'INTEGRATION_OPENBAO_CA_BUNDLE',
    'INTEGRATION_VAULT_CA_BUNDLE',
}
SCOPED_PROVIDER_ORIGIN_KEYS = {
    'INTEGRATION_VAULT_ALLOWED_ORIGINS',
    'INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
}
RETIRED_PROVIDER_ORIGIN_KEYS = {'INTEGRATION_HARBOR_ALLOWED_ORIGINS'}
SHARED_PROVIDER_TRUST_KEYS = (
    SCOPED_PROVIDER_CA_KEYS
    | SCOPED_PROVIDER_ORIGIN_KEYS
    | RETIRED_PROVIDER_ORIGIN_KEYS
    | {'INTEGRATION_HARBOR_CA_BUNDLE', 'INTEGRATION_MINIO_CA_BUNDLE'}
)
MODE_SPECIFIC_KEYS = (
    SHARED_PROVIDER_TRUST_KEYS
    | INSTALLER_SELECTION_KEYS
    | LEGACY_STORAGE_TARGET_KEYS
    | NATIVE_STARTUP_KEYS
    | NATIVE_STORAGE_KEYS
    | ISOLATED_PROFILE_KEYS
    | LEGACY_STATIC_CREDENTIAL_KEYS
    | LEGACY_STORAGE_SELECTOR_KEYS
)
DEV_PRIVATE_KEYS = DEV_GENERATED_KEYS | LEGACY_STARTUP_KEYS
COMPOSE_COMPAT_KEYS = {'KAORI_ENV_FILE', 'KAORI_BIND_ADDRESS', 'KAORI_PORT', 'KAORI_RELEASE_ENV_FILE'}
# The root Compose default has POSTGRES_PASSWORD for non-DevContainer uses.
# In the DevContainer this value comes exclusively from the host-only
# postgres-bootstrap.env and MUST NOT be documented or active in the
# application .env template forwarded to Flask/Celery/Beat.
DEVCONTAINER_BOOTSTRAP_SECRET_KEYS = {'POSTGRES_PASSWORD'}

RC_REQUIRED_KEYS = {
    'KAORI_IMAGE',
    'APP_VERSION',
    'APP_BUILD_SHA',
    'APP_BUILD_DATE',
    'KAORI_PORT',
    'SECRET_KEY',
    'INTEGRATION_CREDENTIAL_KEY',
    'POSTGRES_PASSWORD',
    'REDIS_PASSWORD',
    'ADMIN_USERNAME',
    'ADMIN_EMAIL',
    'ADMIN_PASSWORD',
    'KAORI_PUBLIC_BASE_URL',
    'TRUSTED_HOSTS',
    'PROXY_FIX_ENABLED',
}

RC_INHERITED_SAFE_DEFAULT_KEYS = {
    'RATELIMIT_ENABLED',
    'AUTH_ALLOW_SUPER_ADMIN_REMEMBER_ME',
    'AUTH_LOCKOUT_MONITOR_ALLOWED',
    'AUTH_LOCKOUT_ENFORCEMENT_ALLOWED',
    'AUTH_BREAK_GLASS_RECOVERY_ALLOWED',
    'AUTH_ABUSE_SIGNAL_ENABLED',
    'AUTH_LOGIN_ORIGIN_BUDGET_ENABLED',
    'KUBERNETES_SECRET_REVEAL_ENABLED',
    'REPORT_STORAGE_BACKEND',
    'REPORT_LOCAL_STORAGE_DIR',
    'REPORT_RENDER_STAGING_DIR',
    'REPORT_DOWNLOAD_CACHE_DIR',
    'ARCHIVE_DOWNLOAD_CACHE_DIR',
    'ARCHIVE_STAGING_DIR',
    'AUTOMATION_EXECUTION_ENABLED',
    'CUSTOM_RUNBOOK_AUTHORING_ENABLED',
}

RUNTIME_ENV_ENTRYPOINTS = (
    'gunicorn.conf.py',
    'celery_worker.py',
    'run.py',
    'scripts/wait_for_db.py',
)
TEST_ONLY_ENV_SOURCE = 'app/config/testing.py'
# This source-qualified secret must never enter general app/web/Beat env files.
# The approved worker config is delivered only to its trusted worker runtime.
WORKER_ONLY_SECRET_AUTHORITIES = {
    'KAORI_VAULT_ALERT_CORRELATION_HMAC_KEY_HEX': (
        'app/intelligence/alert_signals/vault_jobs.py',
        'app/secrets_pki/TELEMETRY_BINDING.md',
    ),
}

COMMON_EXTRA_KEYS = {
    'ADMIN_EMAIL',
    'ADMIN_PASSWORD',
    'ADMIN_USERNAME',
    'DB_WAIT_ATTEMPTS',
    'DB_WAIT_INTERVAL_SECONDS',
    'KAORI_GITHUB_CLIENT_SECRET',
    'KAORI_GOOGLE_CLIENT_SECRET',
    'WAIT_FOR_DB',
}

RETIRED_REPORT_DOMAIN_KEYS = {'REPORT_SCHEDULE_TIMEZONE', 'REPORT_PDF_CLASSIFICATION'}
RETIRED_REPORT_RETENTION_KEYS = {'REPORT_RETENTION_DAYS', 'REPORT_ARCHIVE_RETENTION_DAYS'}

FORBIDDEN_ENV_TOKENS = {
    'INTEGRATION_HARBOR_CA_BUNDLE',
    'INTEGRATION_MINIO_CA_BUNDLE',
    'KAORI_LDAP_CA_BUNDLE',
    'CELERY_WORKER_CONCURRENCY',
    'DEV_ARCHIVE_LOCAL_STORAGE_DIR',
    'DEV_ARCHIVE_STORAGE_BACKEND',
    'DEV_REPORT_LOCAL_STORAGE_DIR',
    'DEV_REPORT_STORAGE_BACKEND',
    'PROD_ARCHIVE_LOCAL_STORAGE_DIR',
    'PROD_ARCHIVE_S3_ACCESS_KEY_ID',
    'PROD_ARCHIVE_S3_BUCKET',
    'PROD_ARCHIVE_S3_ENDPOINT_URL',
    'PROD_ARCHIVE_S3_FORCE_PATH_STYLE',
    'PROD_ARCHIVE_S3_PREFIX',
    'PROD_ARCHIVE_S3_REGION',
    'PROD_ARCHIVE_S3_SECRET_ACCESS_KEY',
    'PROD_ARCHIVE_STORAGE_BACKEND',
    'PROD_REPORT_LOCAL_STORAGE_DIR',
    'PROD_REPORT_S3_ACCESS_KEY_ID',
    'PROD_REPORT_S3_BUCKET',
    'PROD_REPORT_S3_ENDPOINT_URL',
    'PROD_REPORT_S3_FORCE_PATH_STYLE',
    'PROD_REPORT_S3_PREFIX',
    'PROD_REPORT_S3_REGION',
    'PROD_REPORT_S3_SECRET_ACCESS_KEY',
    'PROD_REPORT_STORAGE_BACKEND',
    'REPORT_PUBLIC_BASE_URL',
    'REPORT_TELEGRAM_BOT_TOKEN',
    'REPORT_TELEGRAM_CHAT_ID',
    'REPORT_DELIVERY_TIMEOUT_SECONDS',
}

SENSITIVE_KEYS = {
    'SECRET_KEY',
    'INTEGRATION_CREDENTIAL_KEY',
    'INTEGRATION_CREDENTIAL_PREVIOUS_KEYS',
    'REDIS_PASSWORD',
    'DATABASE_URL',
    'REDIS_URL',
    'CELERY_BROKER_URL',
    'CELERY_RESULT_BACKEND',
    'RATELIMIT_STORAGE_URI',
    'REPORT_S3_ACCESS_KEY_ID',
    'REPORT_S3_SECRET_ACCESS_KEY',
    'ARCHIVE_S3_ACCESS_KEY_ID',
    'ARCHIVE_S3_SECRET_ACCESS_KEY',
    'ADMIN_PASSWORD',
    'KAORI_LDAP_BIND_PASSWORD',
    'KAORI_GOOGLE_CLIENT_SECRET',
    'KAORI_GITHUB_CLIENT_SECRET',
    'RESOLVER_TOKEN_SIGNING_KEY',
}

DEPLOYMENT_KEYS = {
    'KAORI_APP_ENV_FILE',
    'KAORI_SECRETS_ENV_FILE',
    'KAORI_POSTGRES_ADMIN_ENV_FILE',
    'KAORI_POSTGRES_MIGRATION_ENV_FILE',
    'KAORI_BUNDLED_FRESH_BOOTSTRAP',
    'KAORI_BUNDLED_SCHEMA_CUTOVER',
    'KAORI_ACTIVE_RELEASE_ENV_FILE',
    'POSTGRES_DB',
    'POSTGRES_USER',
    'KAORI_POSTGRES_IMAGE',
    'KAORI_REDIS_IMAGE',
}


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def documented_env_keys(relative: str) -> set[str]:
    return {match.group(1) for line in read(relative).splitlines() if (match := ENV_ASSIGNMENT.match(line)) is not None}


def active_env_keys(relative: str) -> list[str]:
    return [
        match.group(1)
        for line in read(relative).splitlines()
        if (match := ACTIVE_ENV_ASSIGNMENT.match(line)) is not None
    ]


def accessed_env_keys(*relatives: str) -> set[str]:
    keys: set[str] = set()
    for relative in relatives:
        keys.update(ENV_ACCESS.findall(read(relative)))
    return keys


def runtime_python_sources() -> tuple[str, ...]:
    app_sources = tuple(
        str(path.relative_to(ROOT))
        for path in sorted((ROOT / 'app').rglob('*.py'))
        if str(path.relative_to(ROOT)) != TEST_ONLY_ENV_SOURCE
    )
    entrypoints = tuple(relative for relative in RUNTIME_ENV_ENTRYPOINTS if (ROOT / relative).is_file())
    return app_sources + entrypoints


def verify_worker_only_secrets(
    *,
    runtime_sources: tuple[str, ...],
    shared_documented_keys: set[str],
) -> set[str]:
    """Admit only a documented worker-only env reader, never shared runtime secrets."""
    for key, (owner, documentation) in WORKER_ONLY_SECRET_AUTHORITIES.items():
        if key in shared_documented_keys:
            raise AssertionError(f'Worker-only secret must not be listed in shared environment templates: {key}')
        authority = read(documentation)
        if key not in authority or 'Worker-only secret:' not in authority or 'trusted worker runtime' not in authority:
            raise AssertionError(f'{key}: worker-only secret authority is missing or unqualified')
        readers = sorted(path for path in runtime_sources if key in accessed_env_keys(path))
        if readers != [owner]:
            raise AssertionError(f'{key}: only {owner} may read this worker-only secret; found {readers}')
    return set(WORKER_ONLY_SECRET_AUTHORITIES)


def compose_env_keys(*relatives: str) -> set[str]:
    keys: set[str] = set()
    for relative in relatives:
        keys.update(COMPOSE_ENV.findall(read(relative)))
    return keys


def assert_no_duplicates(relative: str) -> None:
    keys = active_env_keys(relative)
    duplicates = sorted({key for key in keys if keys.count(key) > 1})
    if duplicates:
        raise AssertionError(f'{relative} contains duplicate active variables: {", ".join(duplicates)}')


def verify_mode_specific_ownership(development_keys: set[str], persistent_sets: dict[str, set[str]]) -> set[str]:
    """Require exact documented owners; never treat a prefix as an exemption."""
    guide = read(OWNERSHIP_GUIDE)
    owned = MODE_SPECIFIC_KEYS | DEV_PRIVATE_KEYS
    undocumented = sorted(key for key in owned if f'`{key}`' not in guide)
    if undocumented:
        raise AssertionError('Mode-specific environment ownership is undocumented: ' + ', '.join(undocumented))
    if documented_env_keys(NATIVE_STARTUP_TEMPLATE) != NATIVE_STARTUP_KEYS:
        raise AssertionError('Protected native startup template has drifted from its exact authority')
    assert_no_duplicates(NATIVE_STARTUP_TEMPLATE)

    leaked_development = sorted((owned | DEVCONTAINER_BOOTSTRAP_SECRET_KEYS) & development_keys)
    if leaked_development:
        raise AssertionError(
            'Private or mode-specific inputs in development template: ' + ', '.join(leaked_development)
        )
    persistent_union = set().union(*persistent_sets.values())
    leaked_production = sorted(MODE_SPECIFIC_KEYS & persistent_union)
    if leaked_production:
        raise AssertionError('Mode-specific inputs in normal server templates: ' + ', '.join(leaked_production))
    if not DEV_PRIVATE_KEYS.issubset(persistent_sets[SECRETS_TEMPLATE]):
        raise AssertionError('Legacy server or installer credential authority is undocumented')
    if SHARED_PROVIDER_TRUST_KEYS & documented_env_keys(RC_EXAMPLE_TEMPLATE):
        raise AssertionError('Standalone example must not declare shared provider trust inputs')
    if LEGACY_STORAGE_SELECTOR_KEYS & documented_env_keys(RC_EXAMPLE_TEMPLATE):
        raise AssertionError('Standalone example must not declare legacy storage selectors')
    native_fresh = read('.devcontainer/compose.fresh-native.yml')
    if any(re.search(rf'^\s*{key}\s*:', native_fresh, re.MULTILINE) for key in LEGACY_STORAGE_SELECTOR_KEYS):
        raise AssertionError('Native fresh overlay must not inject legacy storage selectors')
    return owned


def verify_fresh_storage_env(path: Path) -> None:
    """Reject obsolete storage inputs from a real fresh application ENV; never display values."""
    retired = (
        LEGACY_STORAGE_SELECTOR_KEYS
        | LEGACY_STORAGE_TARGET_KEYS
        | NATIVE_STORAGE_KEYS
        | RETIRED_REPORT_DOMAIN_KEYS
        | RETIRED_REPORT_RETENTION_KEYS
        | {key for key in LEGACY_STATIC_CREDENTIAL_KEYS if key.startswith(('REPORT_', 'ARCHIVE_'))}
        | {'AWS_CA_BUNDLE'}
    )
    assignment = re.compile(r"""^[ \t]*(?:export[ \t]+)?['"]?([A-Z][A-Z0-9_]*)['"]?[ \t]*=""")
    keys = {
        match.group(1)
        for line in path.read_text(encoding='utf-8-sig').splitlines()
        if (match := assignment.match(line)) is not None
    }
    forbidden_provider = sorted(SHARED_PROVIDER_TRUST_KEYS & keys)
    if forbidden_provider:
        raise AssertionError(
            'Fresh application ENV contains retired provider trust inputs: ' + ', '.join(forbidden_provider)
        )
    forbidden = sorted(retired & keys)
    if forbidden:
        raise AssertionError('Fresh application ENV contains retired storage inputs: ' + ', '.join(forbidden))


def verify_product_template_parity() -> None:
    """Keep the approved candidate schema identical, with capacity-only differences."""
    default = read('.env.example').splitlines()
    capacity = read(PRODUCT_CAPACITY_TEMPLATE).splitlines()
    assert_no_duplicates('.env.example')
    assert_no_duplicates(PRODUCT_CAPACITY_TEMPLATE)
    if active_env_keys('.env.example') != active_env_keys(PRODUCT_CAPACITY_TEMPLATE):
        raise AssertionError('Product ENV active keys or order differ')
    public_keys = documented_env_keys('.env.example') | documented_env_keys(PRODUCT_CAPACITY_TEMPLATE)
    private = (
        RELEASE_KEYS
        | PRODUCT_ADAPTER_OWNED_KEYS
        | SENSITIVE_KEYS
        | MODE_SPECIFIC_KEYS
        | DEVCONTAINER_BOOTSTRAP_SECRET_KEYS
    ) & public_keys
    if private:
        raise AssertionError('Private or adapter-owned product ENV keys: ' + ', '.join(sorted(private)))
    if len(default) != len(capacity):
        raise AssertionError('Product ENV descriptions or grouping differ')
    for first, second in zip(default, capacity, strict=True):
        if first == second:
            continue
        key, separator, value = first.partition('=')
        other_key, other_separator, other_value = second.partition('=')
        if (
            key != other_key
            or key not in PRODUCT_CAPACITY_KEYS
            or not separator
            or not other_separator
            or not re.fullmatch(r'[1-9][0-9]*', value)
            or not re.fullmatch(r'[1-9][0-9]*', other_value)
        ):
            raise AssertionError('Product ENV differs outside reviewed capacity recommendations')
    guide = read(OWNERSHIP_GUIDE)
    for key in PRODUCT_ADAPTER_OWNED_KEYS | RELEASE_KEYS:
        if f'`{key}`' not in guide:
            raise AssertionError(f'Product ENV adapter ownership undocumented: {key}')


def verify() -> None:
    default_keys = accessed_env_keys('app/config/default.py')
    notification_keys = accessed_env_keys('app/integrations/delivery/notification_channels/config.py')
    common_keys = default_keys | notification_keys | COMMON_EXTRA_KEYS
    development_compose_keys = compose_env_keys('compose.yml', '.devcontainer/compose.devcontainer.yml')
    production_config_keys = accessed_env_keys('app/config/production.py', 'gunicorn.conf.py')

    verify_product_template_parity()
    assert_no_duplicates(RC_EXAMPLE_TEMPLATE)
    for relative in PERSISTENT_PRODUCTION_TEMPLATES:
        assert_no_duplicates(relative)

    development_keys = documented_env_keys('.env.example')
    leaking_bootstrap = sorted(DEVCONTAINER_BOOTSTRAP_SECRET_KEYS & development_keys)
    if leaking_bootstrap:
        raise AssertionError(
            'PostgreSQL bootstrap-only secrets must not appear in application .env.example: '
            + ', '.join(leaking_bootstrap)
        )
    persistent_sets = {relative: documented_env_keys(relative) for relative in PERSISTENT_PRODUCTION_TEMPLATES}
    mode_owned = verify_mode_specific_ownership(development_keys, persistent_sets)
    missing_development = sorted(
        (common_keys | development_compose_keys)
        - DEVCONTAINER_BOOTSTRAP_SECRET_KEYS
        - mode_owned
        - PRODUCT_ADAPTER_OWNED_KEYS
        - RELEASE_KEYS
        - development_keys
    )
    if missing_development:
        raise AssertionError('.env.example is missing environment contract keys: ' + ', '.join(missing_development))

    persistent_union = set().union(*persistent_sets.values())
    rc_keys = documented_env_keys(RC_EXAMPLE_TEMPLATE)

    missing_rc = sorted(RC_REQUIRED_KEYS - rc_keys)
    if missing_rc:
        raise AssertionError('RC example is missing required operator inputs: ' + ', '.join(missing_rc))

    duplicated_safe_defaults = sorted(RC_INHERITED_SAFE_DEFAULT_KEYS & rc_keys)
    if duplicated_safe_defaults:
        raise AssertionError(
            'RC example must inherit safe application defaults instead of duplicating: '
            + ', '.join(duplicated_safe_defaults)
        )

    rc_compose_keys = compose_env_keys(RC_EXAMPLE_COMPOSE)
    undocumented_rc_compose = sorted(rc_compose_keys - rc_keys)
    if undocumented_rc_compose:
        raise AssertionError('RC example Compose references undocumented keys: ' + ', '.join(undocumented_rc_compose))

    test_only_keys = accessed_env_keys(TEST_ONLY_ENV_SOURCE)
    non_test_overrides = sorted(key for key in test_only_keys if not key.startswith('TEST_'))
    if non_test_overrides:
        raise AssertionError('Testing config must use TEST_* overrides only: ' + ', '.join(non_test_overrides))

    runtime_sources = runtime_python_sources()
    runtime_keys = accessed_env_keys(*runtime_sources)
    if (RETIRED_PROVIDER_ORIGIN_KEYS | {'INTEGRATION_HARBOR_CA_BUNDLE', 'INTEGRATION_MINIO_CA_BUNDLE'}) & runtime_keys:
        raise AssertionError('Retired provider trust ENV input remains in runtime.')
    retired_report_keys = (RETIRED_REPORT_DOMAIN_KEYS | RETIRED_REPORT_RETENTION_KEYS) & (
        runtime_keys | development_keys | persistent_union | rc_keys
    )
    if retired_report_keys:
        raise AssertionError('Retired Report ENV inputs remain: ' + ', '.join(sorted(retired_report_keys)))
    worker_only_secrets = verify_worker_only_secrets(
        runtime_sources=runtime_sources,
        shared_documented_keys=development_keys | persistent_union | rc_keys,
    )
    documented_runtime_inventory = (
        development_keys
        | persistent_union
        | rc_keys
        | RELEASE_KEYS
        | COMPOSE_COMPAT_KEYS
        | worker_only_secrets
        | mode_owned
        | PRODUCT_ADAPTER_OWNED_KEYS
    )
    undocumented_runtime = sorted(runtime_keys - documented_runtime_inventory)
    if undocumented_runtime:
        raise AssertionError('Runtime reads undocumented environment keys: ' + ', '.join(undocumented_runtime))
    required_runtime = (common_keys | production_config_keys) - RELEASE_KEYS - MODE_SPECIFIC_KEYS
    missing_runtime = sorted(required_runtime - persistent_union)
    if missing_runtime:
        raise AssertionError('Split production environment is missing runtime keys: ' + ', '.join(missing_runtime))

    ownership: dict[str, list[str]] = {}
    for relative, keys in persistent_sets.items():
        for key in keys:
            ownership.setdefault(key, []).append(relative)
    overlaps = {key: paths for key, paths in ownership.items() if len(paths) > 1}
    if overlaps:
        details = '; '.join(f'{key}: {", ".join(paths)}' for key, paths in sorted(overlaps.items()))
        raise AssertionError('Persistent production environment keys must have one authority: ' + details)

    app_keys = persistent_sets[APP_TEMPLATE]
    secret_keys = persistent_sets[SECRETS_TEMPLATE]
    deploy_keys = persistent_sets[DEPLOY_TEMPLATE]
    missing_sensitive = sorted(SENSITIVE_KEYS - LEGACY_STATIC_CREDENTIAL_KEYS - secret_keys)
    if missing_sensitive:
        raise AssertionError('secrets.env.example is missing sensitive keys: ' + ', '.join(missing_sensitive))
    leaked_sensitive = sorted(SENSITIVE_KEYS & (app_keys | deploy_keys))
    if leaked_sensitive:
        raise AssertionError('Sensitive keys leaked outside secrets.env.example: ' + ', '.join(leaked_sensitive))
    # Server-only PostgreSQL credentials are independent of app.env/secrets.env.
    # Legacy co-location would leak superuser or DDL authority to all workers.
    admin_keys = documented_env_keys('deploy/env/postgres-admin.env.example')
    migration_keys = documented_env_keys('deploy/env/postgres-migrate.env.example')
    if admin_keys != {'POSTGRES_PASSWORD'} or migration_keys != {'KAORI_DB_MIGRATION_URL'}:
        raise AssertionError('Server-only PostgreSQL credential examples have drifted')
    if (admin_keys | migration_keys) & persistent_union:
        raise AssertionError('PostgreSQL privileged credentials must not appear in runtime env files')
    if 'DATABASE_URL=postgresql://kaori_runtime:' not in read(SECRETS_TEMPLATE):
        raise AssertionError('Bundled production runtime must use restricted PostgreSQL role')

    missing_deployment = sorted(DEPLOYMENT_KEYS - deploy_keys)
    if missing_deployment:
        raise AssertionError('deploy.env.example is missing adapter keys: ' + ', '.join(missing_deployment))

    for key in RELEASE_KEYS:
        if key in persistent_union:
            raise AssertionError(f'Persistent production environment must not define release-managed {key}')

    production_compose_keys = compose_env_keys('compose.production.yml', 'deploy/server/compose.server.yml')
    undocumented_compose = sorted(production_compose_keys - persistent_union - RELEASE_KEYS - COMPOSE_COMPAT_KEYS)
    if undocumented_compose:
        raise AssertionError('Compose references undocumented production keys: ' + ', '.join(undocumented_compose))

    source_contract = '\n'.join(
        (
            read('.env.example'),
            read(PRODUCT_CAPACITY_TEMPLATE),
            *(read(relative) for relative in PERSISTENT_PRODUCTION_TEMPLATES),
            read('app/config/default.py'),
            read('app/config/development.py'),
            read('app/config/production.py'),
            read('scripts/validate_production_env.py'),
        )
    )
    forbidden_hits = sorted(token for token in FORBIDDEN_ENV_TOKENS if token in source_contract)
    if forbidden_hits:
        raise AssertionError('Legacy/obsolete environment variables remain: ' + ', '.join(forbidden_hits))

    operational = read(APP_TEMPLATE)
    for token in (
        'KAORI_PUBLIC_BASE_URL=',
        'TLS_CERTIFICATE_RENEWAL_WINDOW_DAYS=',
        'TLS_CERTIFICATE_CRITICAL_WINDOW_DAYS=',
        'INTEGRATION_RUNTIME_MONITORING_ENABLED=',
        'INTEGRATION_RUNTIME_MONITORING_INTERVAL_MINUTES=',
        'ALERT_SIGNAL_EVALUATION_ENABLED=',
        'ALERT_SIGNAL_EVALUATION_INTERVAL_MINUTES=',
        'ALERT_INTELLIGENCE_NOTIFICATION_ENABLED=',
        'NOTIFICATION_DELIVERY_TIMEOUT_SECONDS=',
        'JOB_MAINTENANCE_WORKER_CPU_LIMIT=',
        'JOB_MAINTENANCE_WORKER_MEMORY_LIMIT=',
    ):
        if token not in operational:
            raise AssertionError(f'{APP_TEMPLATE} is missing required operational setting {token[:-1]}')

    # Runtime-mode drift guard: a local standalone RC is neither a Dev
    # Container nor a shortcut around the split governed-server overlay.
    local_standalone = read('example/kaori/compose.yml')
    dev_compose = read('compose.yml')
    devcontainer_compose = read('.devcontainer/compose.devcontainer.yml')
    for path, source, marker in (
        ('compose.yml', dev_compose, '127.0.0.1:${POSTGRES_PORT:-5432}:5432'),
        ('compose.yml', dev_compose, '127.0.0.1:${REDIS_PORT:-6379}:6379'),
        ('.devcontainer/compose.devcontainer.yml', devcontainer_compose, '127.0.0.1:5000:5000'),
        ('example/kaori/compose.yml', local_standalone, '127.0.0.1:${KAORI_PORT:-5000}:5000'),
        ('example/kaori/compose.yml', local_standalone, '--queues=inventory,registry-security,'),
    ):
        if marker not in source:
            raise AssertionError(f'{path} is missing local-mode runtime safeguard: {marker}')

    tasks = json.loads(read('.vscode/tasks.json'))['tasks']
    watcher = [task for task in tasks if task.get('label') == 'KAORI: Watch Tailwind CSS']
    if (
        len(watcher) != 1
        or watcher[0].get('command') != 'npm run watch-css'
        or 'runOn' in watcher[0].get('runOptions', {})
        or watcher[0].get('runOptions', {}).get('instanceLimit') != 1
        or watcher[0].get('isBackground') is not True
    ):
        raise AssertionError('Dev Container Tailwind watcher must be manually started after frontend bootstrap')

    for document in (
        'docs/RUNNING.md',
        'docs/DEPLOYMENT.md',
        'docs/deployment/RELEASE_GOVERNANCE.md',
    ):
        source = read(document)
        for stale in (
            'cp .env.production.example .env.production',
            '/etc/kaori/.env.production',
            'docker compose -f compose.production.yml up -d',
        ):
            if stale in source:
                raise AssertionError(f'{document} still instructs obsolete production deployment: {stale}')

    runtime_guide = read('docs/RUNNING.md')
    for mode_marker in (
        'Mode 1',
        'Mode 2',
        'Mode 3',
        'deploy/server/compose.server.yml',
        'example/kaori/compose.yml',
    ):
        if mode_marker not in runtime_guide:
            raise AssertionError(f'docs/RUNNING.md does not describe the supported {mode_marker} runtime')

    print(
        'PASS — KAORI Environment Contract · '
        f'{len(development_keys)} canonical product candidate keys / '
        f'{len(app_keys)} app + {len(secret_keys)} secret + {len(deploy_keys)} deploy + '
        f'{len(rc_keys)} RC example keys'
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='KAORI environment contract')
    parser.add_argument('--fresh-storage-env', type=Path, metavar='PATH')
    args = parser.parse_args()
    if args.fresh_storage_env is not None:
        try:
            verify_fresh_storage_env(args.fresh_storage_env)
        except AssertionError as exc:
            parser.exit(1, f'ABORT: {exc}\n')
        except (OSError, UnicodeError):
            parser.exit(1, 'ABORT: fresh application ENV could not be read\n')
        print('FRESH_STORAGE_ENV=PASS; names-only application ENV admission')
    else:
        verify()

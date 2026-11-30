from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlparse

TRUE_VALUES = {'1', 'true', 'yes', 'y', 'on'}
PLACEHOLDER_FRAGMENTS = {
    'change-me',
    'replace-me',
    'your-organization',
    'example.com',
}


def _value(name: str) -> str:
    return (os.getenv(name) or '').strip()


def _is_true(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in TRUE_VALUES


def _contains_placeholder(value: str) -> bool:
    lowered = value.lower()
    return any(fragment in lowered for fragment in PLACEHOLDER_FRAGMENTS)


# Native server candidate. Deliberately not wired into main() or deployment
# until the server adapter, migrations and all runtime consumers are admitted.
@dataclass(frozen=True, slots=True, repr=False)
class NativeStartupMaterial:
    values: dict[str, str] = field(repr=False)


def read_native_startup_material(env: Mapping[str, str]) -> NativeStartupMaterial:
    """Read the five exact protected scopes; never mutate process ENV or log values."""
    from app.security.flask_signing_key import select_startup_signing_key as select_flask
    from app.security.integration_keyring_material import select_protected_keyring
    from app.security.protected_startup_material import parse_version, read_protected_material
    from app.security.resolver_signing_key import select_startup_signing_key as select_resolver
    from app.security.runtime_connection_material import REDIS_KEYS, qualify_database_payload, qualify_redis_payload

    def require(condition: bool) -> None:
        if not condition:
            raise ValueError('Native production startup material is unqualified.')

    def read(scope: str) -> object:
        return read_protected_material(
            env[f'{scope}_MATERIAL_FILE'],
            version=parse_version(env.get(f'{scope}_OPENBAO_VERSION')),
        )

    try:
        require(env.get('APP_ENV') == 'production')
        require(env.get('KAORI_CONFIG_ENV_MODE') == 'process' and env.get('FLASK_SKIP_DOTENV') == '1')
        require(all(env.get(name) == 'protected-file' for name in (
            'SECRET_KEY_SOURCE', 'INTEGRATION_CREDENTIAL_KEY_SOURCE',
            'RESOLVER_TOKEN_SIGNING_KEY_SOURCE', 'DATABASE_URL_SOURCE', 'REDIS_CONNECTION_SOURCE',
        )))
        # Independent bootstrap inputs are never a normal server runtime source.
        require(not any(env.get(name) for name in (
            'SECRET_KEY', 'INTEGRATION_CREDENTIAL_KEY', 'INTEGRATION_CREDENTIAL_PREVIOUS_KEYS',
            'RESOLVER_TOKEN_SIGNING_KEY', 'DATABASE_URL', *REDIS_KEYS, 'REDIS_PASSWORD',
            'ADMIN_PASSWORD', 'POSTGRES_PASSWORD', 'KAORI_RUNTIME_PASSWORD',
            'KAORI_MIGRATOR_PASSWORD', 'KAORI_DB_MIGRATION_URL', 'BAO_PG_CONNECTION_URL',
            'REPORT_S3_ACCESS_KEY_ID', 'REPORT_S3_SECRET_ACCESS_KEY',
            'ARCHIVE_S3_ACCESS_KEY_ID', 'ARCHIVE_S3_SECRET_ACCESS_KEY',
            'KAORI_LDAP_BIND_PASSWORD', 'KAORI_GOOGLE_CLIENT_SECRET', 'KAORI_GITHUB_CLIENT_SECRET',
        )))
        flask = select_flask(env)
        require(isinstance(flask, str))
        assert isinstance(flask, str)
        keyring = select_protected_keyring(env)
        resolver = select_resolver(env)
        keys = (flask, keyring.current, *keyring.previous, resolver)
        require(all(len(key) >= 32 and not _contains_placeholder(key) for key in keys))
        require(len(set(keys)) == len(keys))
        database = qualify_database_payload(read('DATABASE'))
        require(not _contains_placeholder(database))
        redis = qualify_redis_payload(read('REDIS'))
        values = {
            'SECRET_KEY': flask,
            'INTEGRATION_CREDENTIAL_KEY': keyring.current,
            'INTEGRATION_CREDENTIAL_PREVIOUS_KEYS': ','.join(keyring.previous),
            'RESOLVER_TOKEN_SIGNING_KEY': resolver,
            'DATABASE_URL': database,
        }
        for name in REDIS_KEYS:
            value = redis[name]
            if not isinstance(value, str) or not urlparse(value).password or _contains_placeholder(value):
                raise ValueError('Native production Redis authentication is unqualified.')
            values[name] = value
        return NativeStartupMaterial(values)
    except Exception:
        raise ValueError('Native production startup material is unqualified.') from None


def _validate_int_range(
    errors: list[str],
    name: str,
    minimum: int,
    maximum: int | None = None,
) -> None:
    raw = _value(name)
    try:
        value = int(raw)
    except ValueError:
        errors.append(f'{name} must be an integer.')
        return
    if value < minimum or (maximum is not None and value > maximum):
        if maximum is None:
            errors.append(f'{name} must be greater than or equal to {minimum}.')
        else:
            errors.append(f'{name} must be between {minimum} and {maximum}.')


def main() -> int:
    errors: list[str] = []
    warnings: list[str] = []

    if _value('APP_ENV') != 'production':
        errors.append('APP_ENV must be production.')

    image = _value('KAORI_IMAGE')
    if not image:
        errors.append('KAORI_IMAGE is required.')
    elif _contains_placeholder(image):
        errors.append('KAORI_IMAGE still contains an example placeholder.')
    elif image.endswith(':latest') or ':' not in image.rsplit('/', 1)[-1]:
        warnings.append('Use an immutable version or commit-SHA image tag, not an untagged/latest image.')

    secret_key = _value('SECRET_KEY')
    if len(secret_key) < 32:
        errors.append('SECRET_KEY must contain at least 32 characters; 64+ is recommended.')
    elif _contains_placeholder(secret_key):
        errors.append('SECRET_KEY still contains a placeholder value.')

    credential_key = _value('INTEGRATION_CREDENTIAL_KEY')
    if len(credential_key) < 32:
        errors.append('INTEGRATION_CREDENTIAL_KEY must contain at least 32 characters.')
    elif _contains_placeholder(credential_key):
        errors.append('INTEGRATION_CREDENTIAL_KEY still contains a placeholder value.')
    elif credential_key == secret_key:
        errors.append('INTEGRATION_CREDENTIAL_KEY must be independent from SECRET_KEY.')

    previous_credential_keys = [
        value.strip() for value in _value('INTEGRATION_CREDENTIAL_PREVIOUS_KEYS').split(',') if value.strip()
    ]
    for index, previous_key in enumerate(previous_credential_keys, start=1):
        if len(previous_key) < 32:
            errors.append(f'INTEGRATION_CREDENTIAL_PREVIOUS_KEYS entry {index} must contain at least 32 characters.')
        elif _contains_placeholder(previous_key):
            errors.append(f'INTEGRATION_CREDENTIAL_PREVIOUS_KEYS entry {index} contains a placeholder value.')
    if credential_key and credential_key in previous_credential_keys:
        errors.append('INTEGRATION_CREDENTIAL_PREVIOUS_KEYS must not include the active key.')

    if _is_true('CUSTOM_RUNBOOK_AUTHORING_ENABLED', False):
        errors.append(
            'CUSTOM_RUNBOOK_AUTHORING_ENABLED must remain false in production until KAORI promotes custom '
            'authoring to a tested capability.'
        )

    automation_execution_enabled = _is_true('AUTOMATION_EXECUTION_ENABLED', False)
    if automation_execution_enabled and not _is_true('AUTOMATION_LIFECYCLE_RECONCILIATION_ENABLED', True):
        errors.append(
            'AUTOMATION_LIFECYCLE_RECONCILIATION_ENABLED must remain true when infrastructure execution is enabled.'
        )

    resolver_actions = {value.strip() for value in _value('RESOLVER_ENABLED_ACTIONS').split(',') if value.strip()}
    supported_resolver_actions = {'kubernetes.deployment.restart'}
    if automation_execution_enabled and not resolver_actions:
        errors.append(
            'AUTOMATION_EXECUTION_ENABLED=true requires at least one explicitly allowlisted RESOLVER_ENABLED_ACTIONS entry.'
        )
    unknown_resolver_actions = sorted(resolver_actions - supported_resolver_actions)
    if unknown_resolver_actions:
        errors.append(
            'RESOLVER_ENABLED_ACTIONS contains unsupported actions: ' + ', '.join(unknown_resolver_actions) + '.'
        )
    if resolver_actions:
        resolver_key = _value('RESOLVER_TOKEN_SIGNING_KEY')
        if len(resolver_key) < 32:
            errors.append(
                'RESOLVER_TOKEN_SIGNING_KEY must contain at least 32 characters when resolver actions are enabled.'
            )
        elif _contains_placeholder(resolver_key):
            errors.append('RESOLVER_TOKEN_SIGNING_KEY still contains a placeholder value.')
        elif resolver_key == secret_key:
            errors.append('RESOLVER_TOKEN_SIGNING_KEY must be independent from SECRET_KEY.')
        resolver_namespaces = {
            value.strip() for value in _value('RESOLVER_KUBERNETES_ALLOWED_NAMESPACES').split(',') if value.strip()
        }
        if 'kubernetes.deployment.restart' in resolver_actions and not resolver_namespaces:
            errors.append(
                'RESOLVER_KUBERNETES_ALLOWED_NAMESPACES is required when Kubernetes resolver actions are enabled.'
            )

    database_url = _value('DATABASE_URL')
    if not database_url:
        errors.append('DATABASE_URL is required.')
    elif urlparse(database_url).scheme not in {'postgresql', 'postgres'}:
        errors.append('DATABASE_URL must use a PostgreSQL URL.')
    elif _contains_placeholder(database_url):
        errors.append('DATABASE_URL still contains a placeholder value.')

    trusted_hosts = [value.strip() for value in _value('TRUSTED_HOSTS').split(',') if value.strip()]
    if not trusted_hosts:
        errors.append('TRUSTED_HOSTS must contain at least one production hostname.')
    elif any('://' in value or '/' in value for value in trusted_hosts):
        errors.append('TRUSTED_HOSTS entries must be hostnames only, without scheme or path.')
    elif any(_contains_placeholder(value) for value in trusted_hosts):
        errors.append('TRUSTED_HOSTS still contains an example placeholder.')

    public_base_url = _value('KAORI_PUBLIC_BASE_URL')
    if not public_base_url:
        errors.append('KAORI_PUBLIC_BASE_URL is required for generated links and outbound notifications.')
    else:
        parsed_public_url = urlparse(public_base_url)
        if parsed_public_url.scheme != 'https' or not parsed_public_url.netloc:
            errors.append('KAORI_PUBLIC_BASE_URL must be an absolute https URL in production.')
        elif _contains_placeholder(public_base_url):
            errors.append('KAORI_PUBLIC_BASE_URL still contains an example placeholder.')

    if _is_true('AUTH_BREAK_GLASS_RECOVERY_ALLOWED', False):
        errors.append('AUTH_BREAK_GLASS_RECOVERY_ALLOWED must remain false in persistent production configuration.')

    if _is_true('RATELIMIT_ENABLED', True):
        storage_uri = _value('RATELIMIT_STORAGE_URI')
        if not storage_uri:
            errors.append('RATELIMIT_STORAGE_URI is required when rate limiting is enabled.')
        elif storage_uri.startswith('memory://'):
            errors.append('RATELIMIT_STORAGE_URI must not use memory:// in production.')

    redis_url = _value('REDIS_URL')
    if not redis_url:
        errors.append('REDIS_URL is required for production readiness and shared state.')

    celery_broker_url = _value('CELERY_BROKER_URL')
    celery_result_backend = _value('CELERY_RESULT_BACKEND')

    for name, value in (
        ('CELERY_BROKER_URL', celery_broker_url),
        ('CELERY_RESULT_BACKEND', celery_result_backend),
    ):
        if not value:
            errors.append(f'{name} is required for background cluster synchronization.')
        elif urlparse(value).scheme not in {'redis', 'rediss'}:
            errors.append(f'{name} must use a Redis URL.')
        elif _contains_placeholder(value):
            errors.append(f'{name} still contains a placeholder value.')

    if celery_broker_url and celery_result_backend and celery_broker_url == celery_result_backend:
        warnings.append('Use separate Redis logical databases for Celery broker and task results.')

    for name, minimum in (
        ('CELERY_RESULT_EXPIRES_SECONDS', 300),
        ('CELERY_VISIBILITY_TIMEOUT_SECONDS', 300),
        ('CLUSTER_SYNC_LOCK_TTL_SECONDS', 300),
        ('CLUSTER_SYNC_COMPLETED_TTL_SECONDS', 30),
        ('INVENTORY_WORKER_CONCURRENCY', 1),
        ('INVENTORY_WORKER_PREFETCH_MULTIPLIER', 1),
        ('INVENTORY_MAX_TASKS_PER_CHILD', 1),
        ('REGISTRY_SECURITY_WORKER_CONCURRENCY', 1),
        ('REGISTRY_SECURITY_WORKER_PREFETCH_MULTIPLIER', 1),
        ('REGISTRY_SECURITY_MAX_TASKS_PER_CHILD', 1),
        ('INTEGRATION_VALIDATION_LOCK_TTL_SECONDS', 300),
        ('INTEGRATION_VALIDATION_WORKER_CONCURRENCY', 1),
        ('INTEGRATION_VALIDATION_MAX_TASKS_PER_CHILD', 1),
        ('INTEGRATION_RUNTIME_WORKER_CONCURRENCY', 1),
        ('INTEGRATION_RUNTIME_MAX_TASKS_PER_CHILD', 1),
        ('ANALYTICS_WORKER_CONCURRENCY', 1),
        ('ANALYTICS_MAX_TASKS_PER_CHILD', 1),
        ('FORECASTING_WORKER_CONCURRENCY', 1),
        ('FORECASTING_MAX_TASKS_PER_CHILD', 1),
        ('JOB_MAINTENANCE_WORKER_CONCURRENCY', 1),
        ('JOB_MAINTENANCE_MAX_TASKS_PER_CHILD', 1),
        ('REPORTS_WORKER_CONCURRENCY', 1),
        ('REPORTS_MAX_TASKS_PER_CHILD', 1),
        ('RESOLVER_EXECUTION_WORKER_CONCURRENCY', 1),
        ('RESOLVER_EXECUTION_MAX_TASKS_PER_CHILD', 1),
        ('RESOLVER_MAINTENANCE_WORKER_CONCURRENCY', 1),
        ('RESOLVER_MAINTENANCE_MAX_TASKS_PER_CHILD', 1),
        ('RESOLVER_MAINTENANCE_INTERVAL_MINUTES', 1),
        ('JOB_MAX_ACTIVE_PER_USER', 1),
        ('JOB_MAX_HEAVY_PER_USER', 1),
        ('JOB_MAX_ACTIVE_PER_RESOURCE', 1),
        ('JOB_QUEUED_STALE_SECONDS', 300),
        ('JOB_RUNNING_STALE_SECONDS', 300),
    ):
        raw = _value(name)
        try:
            if not raw or int(raw) < minimum:
                raise ValueError
        except ValueError:
            errors.append(f'{name} must be an integer greater than or equal to {minimum}.')

    for queue_name, purpose in (
        ('INTEGRATION_VALIDATION_CELERY_QUEUE', 'capability validation'),
        ('INTEGRATION_RUNTIME_CELERY_QUEUE', 'runtime health'),
        ('ANALYTICS_CELERY_QUEUE', 'analytics batch'),
        ('FORECASTING_CELERY_QUEUE', 'forecasting'),
        ('JOB_MAINTENANCE_CELERY_QUEUE', 'job maintenance'),
        ('RETENTION_CELERY_QUEUE', 'retention maintenance'),
        ('REGISTRY_SECURITY_CELERY_QUEUE', 'Artifact Registry security'),
        ('REPORTS_CELERY_QUEUE', 'report jobs'),
        ('REPORT_STORAGE_HEALTH_CELERY_QUEUE', 'report storage health'),
        ('RESOLVER_EXECUTION_CELERY_QUEUE', 'resolver execution'),
        ('RESOLVER_MAINTENANCE_CELERY_QUEUE', 'resolver maintenance'),
    ):
        queue_value = _value(queue_name)
        if not queue_value:
            errors.append(f'{queue_name} is required for {purpose} jobs.')
        elif any(character.isspace() for character in queue_value):
            errors.append(f'{queue_name} must not contain whitespace.')

    if _is_true('INTEGRATION_RUNTIME_MONITORING_ENABLED', True):
        _validate_int_range(errors, 'INTEGRATION_RUNTIME_MONITORING_INTERVAL_MINUTES', 1, 60)

    if _is_true('ALERT_SIGNAL_EVALUATION_ENABLED', True):
        _validate_int_range(errors, 'ALERT_SIGNAL_EVALUATION_INTERVAL_MINUTES', 1, 60)
        _validate_int_range(errors, 'ALERT_SIGNAL_FRESHNESS_MINUTES', 2, 120)
    if _is_true('ALERT_INTELLIGENCE_NOTIFICATION_ENABLED', True):
        _validate_int_range(errors, 'ALERT_INTELLIGENCE_NOTIFICATION_INTERVAL_MINUTES', 1, 60)
    _validate_int_range(errors, 'NOTIFICATION_DELIVERY_TIMEOUT_SECONDS', 1, 60)
    _validate_int_range(errors, 'NOTIFICATION_DELIVERY_MAX_ATTEMPTS', 1, 10)

    _validate_int_range(errors, 'TLS_CERTIFICATE_RENEWAL_WINDOW_DAYS', 1, 365)
    _validate_int_range(errors, 'TLS_CERTIFICATE_CRITICAL_WINDOW_DAYS', 1, 365)
    renewal_days = _value('TLS_CERTIFICATE_RENEWAL_WINDOW_DAYS')
    critical_days = _value('TLS_CERTIFICATE_CRITICAL_WINDOW_DAYS')
    if renewal_days.isdigit() and critical_days.isdigit() and int(critical_days) > int(renewal_days):
        errors.append('TLS_CERTIFICATE_CRITICAL_WINDOW_DAYS must not exceed TLS_CERTIFICATE_RENEWAL_WINDOW_DAYS.')

    if resolver_actions and not _is_true('RESOLVER_MAINTENANCE_ENABLED', True):
        errors.append('RESOLVER_MAINTENANCE_ENABLED must remain enabled when resolver actions are enabled.')

    storage_backend = _value('REPORT_STORAGE_BACKEND').lower() or 'local'
    if storage_backend not in {'local', 's3'}:
        errors.append('REPORT_STORAGE_BACKEND must be local or s3.')
    elif storage_backend == 's3' and not _value('REPORT_S3_BUCKET'):
        errors.append('REPORT_S3_BUCKET is required when S3 storage is selected.')
    elif storage_backend == 'local':
        warnings.append('Local report storage is suitable only for a controlled single-host deployment.')

    if _is_true('PROXY_FIX_ENABLED', True):
        for name in (
            'PROXY_FIX_X_FOR',
            'PROXY_FIX_X_PROTO',
            'PROXY_FIX_X_HOST',
            'PROXY_FIX_X_PORT',
            'PROXY_FIX_X_PREFIX',
        ):
            raw = _value(name)
            try:
                if raw and int(raw) < 0:
                    raise ValueError
            except ValueError:
                errors.append(f'{name} must be a non-negative integer.')

    # Secrets may be supplied by different runtime adapters. When supplied,
    # they must not be the documented examples or weak bootstrap placeholders.
    for name in ('POSTGRES_PASSWORD', 'REDIS_PASSWORD'):
        supplied = _value(name)
        if supplied and _contains_placeholder(supplied):
            errors.append(f'{name} still contains an example placeholder.')

    admin_password = _value('ADMIN_PASSWORD')
    if admin_password:
        if len(admin_password) < 12 or _contains_placeholder(admin_password):
            errors.append('ADMIN_PASSWORD must be at least 12 characters and not an example placeholder.')
        admin_email = _value('ADMIN_EMAIL')
        if not admin_email or _contains_placeholder(admin_email):
            errors.append('ADMIN_EMAIL must identify a configured administrator when ADMIN_PASSWORD is supplied.')
        warnings.append('Remove ADMIN_PASSWORD after the first bootstrap-admin operation.')

    for warning in warnings:
        print(f'WARNING: {warning}')

    if errors:
        for error in errors:
            print(f'ERROR: {error}', file=sys.stderr)
        print(f'Production environment validation failed with {len(errors)} error(s).', file=sys.stderr)
        return 1

    print('Production environment validation passed.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

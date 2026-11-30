#!/usr/bin/env python3
"""Cross-platform local DevContainer PostgreSQL configuration preparation.

The Windows/Linux host launches this with a short-lived Docker Python
container, not a host Python/WSL prerequisite. PostgreSQL credentials are
stored in ignored repository-local /secrets/devcontainer/ env files. This
is trusted local development ONLY: repository bind mounts allow workspace
processes to read the files, so they are not production-grade isolation.

An explicitly mounted, read-only kaori-dev PostgreSQL data volume is the
first-install authority. NEVER rotate/replace credentials for populated data.
Schema and first administrator are initialized only by the guarded virgin
schema Compose job; existing database upgrades remain operator-triggered.
"""

from __future__ import annotations

import base64
import os
import secrets
from pathlib import Path
from urllib.parse import quote, urlsplit

ROOT = Path('/workspace')
APP_ENV = ROOT / '.env'
PG_DATA = Path('/pgdata')
SECRET_DIR = ROOT / 'secrets' / 'devcontainer'
ADMIN_ENV = SECRET_DIR / 'postgres-bootstrap.env'
MIGRATOR_ENV = SECRET_DIR / 'postgres-migrate.env'
BACKUP_ENV = SECRET_DIR / 'application-env-before-three-role.bak'
HOST_OVERRIDES = SECRET_DIR / 'compose.host-overrides.yml'
RUNTIME_OVERRIDES = SECRET_DIR / 'compose.runtime-overrides.yml'
CANONICAL_OPENBAO = ROOT / '.devcontainer' / 'compose.openbao.yml'
RETIRED_NATIVE_KEYS = (
    'DATABASE_URL', 'SECRET_KEY', 'INTEGRATION_CREDENTIAL_KEY',
    'INTEGRATION_CREDENTIAL_PREVIOUS_KEYS', 'RESOLVER_TOKEN_SIGNING_KEY',
    'ADMIN_PASSWORD', 'REPORT_S3_ACCESS_KEY_ID', 'REPORT_S3_SECRET_ACCESS_KEY',
    'ARCHIVE_S3_ACCESS_KEY_ID', 'ARCHIVE_S3_SECRET_ACCESS_KEY',
    'KAORI_LDAP_BIND_PASSWORD', 'KAORI_GOOGLE_CLIENT_SECRET', 'KAORI_GITHUB_CLIENT_SECRET',
)
RUNTIME_ROLE = 'kaori_runtime'
PLACEHOLDER = 'postgresql://kaori_runtime:generated-by-devcontainer-initialize-command@db:5432/kaori'


def abort(message: str) -> None:
    raise SystemExit(f'KAORI DevContainer PostgreSQL: ABORT: {message}')


def env_values(source: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in source.splitlines():
        if line and not line.lstrip().startswith('#') and '=' in line:
            key, value = line.split('=', 1)
            values[key.strip()] = value.strip()
    return values


def set_value(source: str, key: str, value: str) -> str:
    lines = []
    updated = False
    for line in source.splitlines():
        if line.startswith(f'{key}='):
            if not updated:
                lines.append(f'{key}={value}')
                updated = True
        else:
            lines.append(line)
    if not updated:
        lines.append(f'{key}={value}')
    return '\n'.join(lines) + '\n'


def drop_value(source: str, key: str) -> str:
    return '\n'.join(line for line in source.splitlines() if not line.startswith(f'{key}=')) + '\n'


def check_regular_file(path: Path) -> None:
    if path.is_symlink():
        abort('local database config must not be a symlink')
    if path.exists() and not path.is_file():
        abort('local database config must be a regular file')


def create_private(path: Path, value: str) -> None:
    check_regular_file(path)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w', encoding='utf-8') as stream:
        stream.write(value)
    # On Windows bind mounts, host NTFS ACLs are the effective control.
    try:
        path.chmod(0o600)
    except OSError:
        pass


def secure_existing_app_env() -> None:
    """Restrict a legacy local .env before reading or persisting credentials.

    On native Windows bind mounts, the host NTFS ACL remains authoritative;
    an ineffective chmod must fail closed rather than claim secure storage.
    """
    if not APP_ENV.exists():
        return
    try:
        APP_ENV.chmod(0o600)
        if APP_ENV.stat().st_mode & 0o077:
            abort('cannot secure existing local app configuration; verify host file permissions and ACLs')
    except OSError:
        abort('cannot secure existing local app configuration; verify host file permissions and ACLs')

def check_pgdata() -> bool:
    if not PG_DATA.is_dir():
        abort('PostgreSQL Docker data volume is not mounted for safe first-run inspection')
    if (PG_DATA / 'PG_VERSION').is_file():
        return True
    if any(PG_DATA.iterdir()):
        abort('PostgreSQL volume is nonempty but uninitialized; preserve and review it')
    return False


def valid_local_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        return (
            parsed.scheme.startswith('postgresql')
            and parsed.hostname == 'db'
            and (parsed.port or 5432) == 5432
            and parsed.path == '/kaori'
            and parsed.username in ('postgres', 'kaori', RUNTIME_ROLE)
            and bool(parsed.password)
        )
    except ValueError:
        return False


def main() -> None:
    if os.getenv('KAORI_DEV_DOCKER_INIT') != '1':
        abort('cross-platform Docker initializeCommand is required')
    if not (ROOT / '.env.example').is_file():
        abort('repository workspace is not mounted at /workspace')
    check_regular_file(APP_ENV)
    secure_existing_app_env()
    # The ignored secrets directory itself must not redirect through a
    # symlink. This is a trusted development workspace, but avoid accidental
    # writes into an unrelated checkout or host path.
    for folder in (ROOT / 'secrets', SECRET_DIR):
        if folder.is_symlink():
            abort('local PostgreSQL secrets directory must not be a symlink')
        if folder.exists() and not folder.is_dir():
            abort('local PostgreSQL secrets directory path must be a directory')
    check_regular_file(ADMIN_ENV)
    check_regular_file(MIGRATOR_ENV)
    check_regular_file(BACKUP_ENV)
    check_regular_file(HOST_OVERRIDES)
    check_regular_file(RUNTIME_OVERRIDES)

    data_exists = check_pgdata()
    source = (
        APP_ENV.read_text(encoding='utf-8') if APP_ENV.exists() else (ROOT / '.env.example').read_text(encoding='utf-8')
    )
    values = env_values(source)
    mode = values.get('KAORI_DEV_RUNTIME_MODE', 'env')
    if mode not in ('env', 'openbao'):
        abort('unsupported DevContainer runtime mode')
    fresh_native = os.getenv('KAORI_DEV_FRESH_NATIVE') == '1'
    if fresh_native and (data_exists or APP_ENV.exists() or ADMIN_ENV.exists() or MIGRATOR_ENV.exists() or RUNTIME_OVERRIDES.exists()):
        abort('native first provisioning requires a virgin isolated target')
    native = mode == 'openbao' or fresh_native
    if native and not data_exists and not fresh_native:
        abort('OpenBao runtime mode requires an independently provisioned populated database')
    if native and not fresh_native:
        # The existing canonical native runtime never needs retired ENV inputs.
        # Inspect all assignments, not only the last duplicate value.
        for line in source.splitlines():
            key, separator, value = line.strip().partition('=')
            if separator and key.removeprefix('export ').strip() in RETIRED_NATIVE_KEYS and value.strip():
                abort('retired application credential in native ENV; preserve and review configuration')
    if not native and RUNTIME_OVERRIDES.exists() and RUNTIME_OVERRIDES.read_text(encoding='utf-8') != 'services: {}\n':
        abort('existing native runtime overlay; explicit recovery/reconfiguration required')
    if values.get('APP_ENV', 'development') != 'development':
        abort('only development APP_ENV may use bundled PostgreSQL provisioning')
    if values.get('POSTGRES_DB', 'kaori') != 'kaori':
        abort('expected local PostgreSQL DB name kaori')
    if values.get('POSTGRES_USER', 'postgres') not in ('postgres', 'kaori'):
        abort('unexpected local PostgreSQL bootstrap username')
    for key in (
        'KAORI_MIGRATOR_PASSWORD',
        'KAORI_RUNTIME_PASSWORD',
        'KAORI_DB_MIGRATION_URL',
        'PGPASSWORD',
        'POSTGRES_PASSWORD_FILE',
    ):
        if key in values:
            abort(f'{key} must not be present in shared application .env')

    if ADMIN_ENV.exists() != MIGRATOR_ENV.exists():
        abort('incomplete repo-local database credential files; recover them')
    credentials_exist = ADMIN_ENV.exists()
    if data_exists and not credentials_exist:
        abort('existing PostgreSQL data has no matching local secrets; recovery required')
    if credentials_exist and not APP_ENV.exists():
        abort('database credentials exist but application .env is absent; recover it')

    configured_url = values.get('DATABASE_URL', '')
    if configured_url and configured_url != PLACEHOLDER and not valid_local_url(configured_url):
        abort('DATABASE_URL points outside the approved local DevContainer database')

    if credentials_exist:
        a = env_values(ADMIN_ENV.read_text(encoding='utf-8'))
        m = env_values(MIGRATOR_ENV.read_text(encoding='utf-8'))
        if set(a) != {'POSTGRES_PASSWORD', 'KAORI_RUNTIME_PASSWORD'} or set(m) != {'KAORI_MIGRATOR_PASSWORD'}:
            abort('invalid local PostgreSQL credential-file authority')
        if len({a['POSTGRES_PASSWORD'], a['KAORI_RUNTIME_PASSWORD'], m['KAORI_MIGRATOR_PASSWORD']}) != 3:
            abort('PostgreSQL role credentials must be different')
        if not all(len(p) >= 16 for p in (*a.values(), *m.values())):
            abort('invalid persisted PostgreSQL role credential')
        runtime_pw = a['KAORI_RUNTIME_PASSWORD']
        expected_url = f'postgresql://kaori_runtime:{quote(runtime_pw, safe="")}@db:5432/kaori'
        if (not native or configured_url) and configured_url != expected_url:
            abort('runtime DATABASE_URL mismatches existing secrets; no silent rotation')
    else:
        # No first-volume secrets is safe only when PostgreSQL data volume is empty.
        # A previous (legacy) .env is preserved byte-for-byte BEFORE modifying
        # DATABASE_URL; all unrelated configuration stays as provided.
        if APP_ENV.exists() and configured_url and configured_url != PLACEHOLDER:
            SECRET_DIR.mkdir(parents=True, exist_ok=True)
            if BACKUP_ENV.exists():
                abort('existing migration backup is present; manual review required')
            create_private(BACKUP_ENV, source)
            print('KAORI: backed up existing app env before fresh-volume URL reconciliation')
        admin_pw = secrets.token_urlsafe(36)
        runtime_pw = secrets.token_urlsafe(36)
        migrate_pw = secrets.token_urlsafe(36)
        SECRET_DIR.mkdir(parents=True, exist_ok=True)
        create_private(ADMIN_ENV, f'POSTGRES_PASSWORD={admin_pw}\nKAORI_RUNTIME_PASSWORD={runtime_pw}\n')
        create_private(MIGRATOR_ENV, f'KAORI_MIGRATOR_PASSWORD={migrate_pw}\n')
        expected_url = f'postgresql://kaori_runtime:{quote(runtime_pw, safe="")}@db:5432/kaori'

    source = drop_value(source, 'POSTGRES_PASSWORD')
    source = drop_value(source, 'KAORI_DEV_RUNTIME_DATABASE_URL')
    source = set_value(source, 'POSTGRES_DB', 'kaori')
    source = set_value(source, 'POSTGRES_USER', 'postgres')
    if fresh_native:
        # Isolated lifecycle provides its own native startup-only overlay.
        # No application credentials are generated into shared ENV.
        for key in RETIRED_NATIVE_KEYS:
            source = drop_value(source, key)
        source = set_value(source, 'KAORI_DEV_RUNTIME_MODE', 'openbao')
        for key in ('FLASK', 'INTEGRATION', 'RESOLVER', 'DATABASE'):
            source = set_value(source, f'{key}_OPENBAO_VERSION', '1')
        mode = 'openbao'
        overlay = 'services: {}\n'
    elif native:
        # Native startup envelopes are provisioned independently of this job.
        # Never recreate legacy application material in a populated installation.
        if not CANONICAL_OPENBAO.is_file():
            abort('canonical OpenBao runtime configuration is missing')
        overlay = CANONICAL_OPENBAO.read_text(encoding='utf-8')
        if not overlay:
            abort('canonical OpenBao runtime configuration is empty')
    else:
        overlay = 'services: {}\n'
        source = set_value(source, 'DATABASE_URL', expected_url)
    if not native and (not values.get('SECRET_KEY') or values['SECRET_KEY'].startswith('replace-')):
        if data_exists:
            abort('existing database with placeholder application SECRET_KEY')
        source = set_value(source, 'SECRET_KEY', secrets.token_urlsafe(48))
    if not native and not values.get('INTEGRATION_CREDENTIAL_KEY'):
        if data_exists:
            abort('existing database with absent integration encryption key')
        source = set_value(
            source,
            'INTEGRATION_CREDENTIAL_KEY',
            base64.urlsafe_b64encode(os.urandom(32)).decode('ascii'),
        )
    if not native and (not values.get('ADMIN_PASSWORD') or values['ADMIN_PASSWORD'].startswith('replace-')):
        if data_exists:
            abort('existing database with placeholder first-admin password')
        source = set_value(source, 'ADMIN_PASSWORD', secrets.token_urlsafe(32))
    if not APP_ENV.exists():
        create_private(APP_ENV, source)
    elif APP_ENV.read_text(encoding='utf-8') != source:
        APP_ENV.write_text(source, encoding='utf-8')
    # VS Code Compose includes this local opt-in overlay after the canonical
    # Compose files. Never overwrite an operator-owned hostname mapping.
    # An empty default preserves Docker DNS behavior for every provider.
    if not HOST_OVERRIDES.exists():
        SECRET_DIR.mkdir(parents=True, exist_ok=True)
        create_private(HOST_OVERRIDES, 'services: {}\n')
    if not RUNTIME_OVERRIDES.exists():
        create_private(RUNTIME_OVERRIDES, overlay)
    elif RUNTIME_OVERRIDES.read_text(encoding='utf-8') != overlay:
        RUNTIME_OVERRIDES.write_text(overlay, encoding='utf-8')
    print(f'KAORI DevContainer: runtime delivery mode={mode}; runtime remains kaori_runtime')
    print('KAORI DevContainer: virgin schema bootstrap delegated to guarded db-first-run')


if __name__ == '__main__':
    main()

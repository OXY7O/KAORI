"""Explicit primary Development DevContainer schema migration (#5747)."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]
PROJECT = 'kaori-dev'
COMPOSE_FILES = (
    'compose.yml',
    '.devcontainer/compose.devcontainer.yml',
    'secrets/devcontainer/compose.host-overrides.yml',
    'secrets/devcontainer/compose.runtime-overrides.yml',
)
REQUIRED_CONFIG_FILES = (
    '.env',
    *COMPOSE_FILES,
    'secrets/devcontainer/postgres-bootstrap.env',
    'secrets/devcontainer/postgres-migrate.env',
)
BIND_KEYS = (
    'KAORI_STARTUP_FLASK_SIGNING_FILE',
    'KAORI_STARTUP_INTEGRATION_KEYRING_FILE',
    'KAORI_STARTUP_RESOLVER_SIGNING_FILE',
    'KAORI_STARTUP_POSTGRESQL_RUNTIME_FILE',
    'KAORI_REPORT_OPENBAO_CA_FILE',
    'KAORI_REPORT_OPENBAO_WEB_SECRET_ID_FILE',
    'KAORI_REPORT_OPENBAO_WORKER_SECRET_ID_FILE',
    'KAORI_REPORT_OPENBAO_MAINTENANCE_SECRET_ID_FILE',
    'KAORI_ARCHIVE_OPENBAO_WEB_SECRET_ID_FILE',
    'KAORI_ARCHIVE_OPENBAO_MAINTENANCE_SECRET_ID_FILE',
    'KAORI_IDP_1_HOST_SECRET_ID_FILE',
)


class MigrationError(RuntimeError):
    """Sanitized operator-facing migration failure."""


def normalize_bind(value: str, distro: str) -> str:
    """Translate only a UNC path belonging to the current WSL distribution."""
    if not value.startswith(('\\\\', '//')):
        return value
    parts = value.replace('\\', '/').split('/')
    if not distro:
        raise MigrationError('WSL_DISTRO_NAME is missing; use the original WSL host terminal, not sudo su.')
    if (
        len(parts) < 5
        or parts[2].lower() not in {'wsl.localhost', 'wsl$'}
        or parts[3].casefold() != distro.casefold()
        or any(part in {'', '.', '..'} for part in parts[4:])
    ):
        raise MigrationError('Unsupported or foreign WSL bind path; inspect local runtime configuration.')
    path = PurePosixPath('/', *parts[4:])
    if not Path(path).is_file():
        raise MigrationError('WSL bind source is unavailable; preserve protected startup material.')
    return str(path)


def local_docker_endpoint(endpoint: str, *, windows: bool) -> bool:
    if windows:
        return endpoint.casefold() in {
            'npipe:////./pipe/docker_engine',
            'npipe:////./pipe/dockerdesktoplinuxengine',
        }
    return endpoint.startswith('unix:///')


def compose_environment(output: str, env: dict[str, str], *, windows: bool = False) -> dict[str, str]:
    """Use Compose's own dotenv interpolation, retaining only known path keys."""
    result = env.copy()
    values = dict(line.split('=', 1) for line in output.splitlines() if '=' in line)
    if not windows and values.get('KAORI_DEV_RUNTIME_MODE') == 'openbao':
        for key in BIND_KEYS:
            if values.get(key):
                try:
                    result[key] = normalize_bind(values[key], env.get('WSL_DISTRO_NAME', ''))
                except MigrationError as exc:
                    raise MigrationError(f'{key}: {exc}') from None
    result['COMPOSE_REMOVE_ORPHANS'] = 'false'
    return result


def compose_command(root: Path, files: tuple[str, ...]) -> list[str]:
    command = [
        'docker',
        'compose',
        '--project-directory',
        str(root),
        '--env-file',
        str(root / '.env'),
        '--project-name',
        PROJECT,
    ]
    for file in files:
        command.extend(('-f', str(root / file)))
    return command


def capture(command: list[str], env: dict[str, str], error: str) -> str:
    result = subprocess.run(command, env=env, text=True, capture_output=True, check=False)
    if result.returncode:
        if 'permission denied' in result.stderr.lower():
            raise MigrationError(f'{error} Permission denied; verify existing host file and Docker access.')
        raise MigrationError(error)
    return result.stdout


_PREFLIGHT = """
import os
from sqlalchemy.engine import make_url
from alembic.config import Config
from alembic.script import ScriptDirectory
from scripts.wait_for_db import MIGRATIONS_DIR, _current_migration_heads, _database_url
try:
    url = _database_url()
    parsed = make_url(url)
    if (os.environ.get('APP_ENV') != 'development' or parsed.username != 'kaori_runtime'
        or parsed.host != 'db' or parsed.database != 'kaori' or (parsed.port or 5432) != 5432
        or not os.environ.get('KAORI_MIGRATOR_PASSWORD')):
        raise ValueError('unqualified identity')
    config = Config(str(MIGRATIONS_DIR / 'alembic.ini'))
    config.set_main_option('script_location', str(MIGRATIONS_DIR))
    graph = ScriptDirectory.from_config(config)
    current = _current_migration_heads(url)
    if not current or len(graph.get_heads()) != 1 or not current <= {revision.revision for revision in graph.walk_revisions()}:
        raise ValueError('unqualified graph')
except Exception:
    raise SystemExit('ABORT: existing database identity or migration ancestry is unqualified') from None
print('DATABASE_MATERIAL_AND_ANCESTRY=PASS')
"""


def in_container() -> bool:
    return Path('/.dockerenv').exists() or Path('/run/.containerenv').exists()


def check_host_files(root: Path) -> None:
    for name in REQUIRED_CONFIG_FILES:
        try:
            with (root / name).open('rb'):
                pass
        except PermissionError:
            raise MigrationError(
                f'Host configuration is not readable: {name}. Preserve existing permissions and credentials.'
            ) from None
        except OSError:
            raise MigrationError(
                f'Existing host configuration is unavailable: {name}. No initialization attempted.'
            ) from None


def migrate(root: Path, *, check: bool) -> None:
    if in_container():
        raise MigrationError('Host execution required; run from Linux/WSL or native Windows outside the DevContainer.')
    windows = sys.platform == 'win32'
    check_host_files(root)
    env = dict(os.environ)
    # Do not target remote engines or permit implicit orphan deletion.
    if env.get('DOCKER_HOST') or env.get('DOCKER_TLS_VERIFY'):
        raise MigrationError('Use the local Docker context without a Docker host override.')
    env['COMPOSE_REMOVE_ORPHANS'] = 'false'
    endpoint = capture(
        ['docker', 'context', 'inspect', '--format', '{{.Endpoints.docker.Host}}'],
        env,
        'Local Docker context is unavailable.',
    ).strip()
    if not local_docker_endpoint(endpoint, windows=windows):
        raise MigrationError('A local Docker context is required (Unix socket or Windows Docker Desktop named pipe).')
    if (
        windows
        and capture(['docker', 'info', '--format', '{{.OSType}}'], env, 'Docker Desktop engine is unavailable.').strip()
        != 'linux'
    ):
        raise MigrationError('Docker Desktop must use Linux containers.')
    # Compose resolves .env and process overrides without sourcing shell code.
    # Never print or persist this interpolation output.
    base = compose_command(root, COMPOSE_FILES[:2])
    env = compose_environment(
        capture(base + ['config', '--environment'], env, 'Cannot resolve local Compose environment.'),
        env,
        windows=windows,
    )
    command = compose_command(root, COMPOSE_FILES)
    capture(command + ['config', '--quiet'], env, 'Compose configuration is unqualified; inspect local overlays.')
    running = capture(
        command + ['ps', '--status', 'running', '--services', 'db', 'redis'],
        env,
        'Cannot inspect existing database and Redis services.',
    ).splitlines()
    if not {'db', 'redis'} <= set(running):
        raise MigrationError('Start the existing DevContainer database and Redis before migration.')
    run = command + ['run', '--rm', '--no-deps']
    preflight = run + ['--entrypoint', 'python', 'db-bootstrap', '-c', _PREFLIGHT]
    if subprocess.run(preflight, env=env, check=False).returncode:
        raise MigrationError('Migration preflight failed; no schema upgrade attempted.')
    if check:
        print('MIGRATION_PREFLIGHT=PASS; no schema changes requested.')
        return
    print('Applying existing upgrade-only migration; no dependency recreation.', flush=True)
    if subprocess.run(
        run + ['db-bootstrap', 'sh', 'scripts/devcontainer/bootstrap-db.sh', '--upgrade-only'], env=env, check=False
    ).returncode:
        raise MigrationError('Migration failed; inspect retained database state before retrying.')
    print('MIGRATION=PASS')


def main() -> int:
    parser = argparse.ArgumentParser(
        prog='KAORI migrate', description='Migrate the existing primary Development DevContainer.'
    )
    parser.add_argument('--check', action='store_true', help='Read-only database and migration ancestry preflight.')
    args = parser.parse_args()
    try:
        migrate(ROOT, check=args.check)
    except (MigrationError, OSError) as exc:
        if isinstance(exc, MigrationError):
            message = str(exc)
        elif isinstance(exc, FileNotFoundError):
            message = 'Required host executable is unavailable; verify Docker Compose on the host.'
        else:
            message = 'Local migration execution is unavailable.'
        print(f'KAORI migrate: ABORT: {message}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

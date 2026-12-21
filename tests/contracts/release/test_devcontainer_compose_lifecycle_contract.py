from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DEV_COMPOSE = ROOT / '.devcontainer' / 'compose.devcontainer.yml'
DEVCONTAINER = ROOT / '.devcontainer' / 'devcontainer.json'
ENSURE_FRONTEND = ROOT / '.devcontainer' / 'ensure-frontend.sh'
VSCODE_TASKS = ROOT / '.vscode' / 'tasks.json'
VSCODE_LAUNCH = ROOT / '.vscode' / 'launch.json'
WAIT_FOR_DB_SCRIPT = ROOT / 'scripts' / 'wait_for_db.py'
DOCKERFILE = ROOT / 'Dockerfile'
DEV_REQUIREMENTS = ROOT / 'requirements' / 'dev.txt'


def read(path: Path) -> str:
    return path.read_text(encoding='utf-8')


def service_section(source: str, service: str) -> str:
    marker = f'  {service}:\n'
    start = source.index(marker)
    remainder = source[start + len(marker) :]
    match = re.search(r'\n  [a-z0-9][a-z0-9-]+:\n', remainder)
    return remainder if match is None else remainder[: match.start()]


def test_devcontainer_uses_isolated_project_and_survives_vscode_disconnect() -> None:
    compose = read(DEV_COMPOSE)
    config = json.loads(read(DEVCONTAINER))

    assert compose.startswith('name: kaori-dev\n')
    assert config['shutdownAction'] == 'none'
    assert 'restart: unless-stopped' in service_section(compose, 'workspace')


def test_devcontainer_defaults_to_explicit_private_https_review() -> None:
    config = json.loads(read(DEVCONTAINER))
    launches = json.loads(read(VSCODE_LAUNCH))['configurations']
    https = launches[0]

    assert config['forwardPorts'] == [5443]
    assert config['portsAttributes']['5443'] == {
        'label': 'KAORI HTTPS',
        'protocol': 'https',
        'onAutoForward': 'openBrowser',
        'requireLocalPort': True,
    }
    assert config['portsAttributes']['5000']['onAutoForward'] == 'ignore'
    assert https['name'] == 'KAORI: Flask (HTTPS)'
    assert https['program'] == '${workspaceFolder}/.vscode/automation-review.py'
    assert '--host=127.0.0.1' in https['args']
    assert '--port=5443' in https['args']
    assert '--no-debugger' in https['args']
    assert '--reload' in https['args']
    assert https['env']['KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW'] == '1'
    assert https['env']['KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW'] == '1'
    assert https['env']['FLASK_DEBUG'] == '0'
    assert {profile['name'] for profile in launches[1:]} == {
        'KAORI: Flask Debug',
        'KAORI: Flask Auto Reload',
    }


def test_devcontainer_starts_every_canonical_worker_and_beat() -> None:
    compose = read(DEV_COMPOSE)
    config = json.loads(read(DEVCONTAINER))
    run_services = set(config['runServices'])
    required_services = {
        'workspace',
        'db',
        'redis',
        'inventory-worker',
        'maintenance-worker',
        'validation-worker',
        'runtime-worker',
        'analytics-worker',
        'reports-worker',
        'forecasting-worker',
        'resolver-execution-worker',
        'resolver-maintenance-worker',
        'beat',
    }

    assert run_services == {'workspace'}
    assert list((ROOT / '.devcontainer').rglob('devcontainer.json')) == [DEVCONTAINER]
    assert not (ROOT / '.devcontainer/legacy').exists()
    for service in required_services - {'db', 'redis'}:
        assert f'  {service}:\n' in compose

    assert 'RESOLVER_EXECUTION_CELERY_QUEUE:-resolver-execution' in compose
    assert 'RESOLVER_MAINTENANCE_CELERY_QUEUE:-resolver-maintenance' in compose


def test_devcontainer_workers_wait_for_current_migration_head_before_starting() -> None:
    compose = read(DEV_COMPOSE)
    wait_script = read(WAIT_FOR_DB_SCRIPT)
    schema_gated_services = {
        'inventory-worker',
        'maintenance-worker',
        'runtime-worker',
        'validation-worker',
        'analytics-worker',
        'reports-worker',
        'forecasting-worker',
        'resolver-execution-worker',
        'resolver-maintenance-worker',
        'beat',
    }

    for service in schema_gated_services:
        section = service_section(compose, service)
        assert 'WAIT_FOR_DB: "true"' in section
        assert 'WAIT_FOR_SCHEMA: "true"' in section

    workspace = service_section(compose, 'workspace')
    assert 'WAIT_FOR_DB: "false"' in workspace
    assert 'WAIT_FOR_SCHEMA' not in workspace

    assert 'ScriptDirectory.from_config' in wait_script
    assert "SELECT to_regclass('public.alembic_version')" in wait_script
    assert 'SELECT version_num FROM alembic_version' in wait_script
    assert 'current_heads == expected_heads' in wait_script
    assert "_env_bool('WAIT_FOR_SCHEMA')" in wait_script


def test_devcontainer_workers_have_graceful_shutdown_windows() -> None:
    compose = read(DEV_COMPOSE)
    expected_grace_periods = {
        'inventory-worker': '45s',
        'maintenance-worker': '45s',
        'runtime-worker': '45s',
        'validation-worker': '45s',
        'analytics-worker': '180s',
        'reports-worker': '180s',
        'forecasting-worker': '300s',
        'resolver-execution-worker': '300s',
        'resolver-maintenance-worker': '45s',
        'beat': '45s',
    }

    for service, period in expected_grace_periods.items():
        section = service_section(compose, service)
        assert 'restart: unless-stopped' in section
        assert f'stop_grace_period: {period}' in section


def test_tailwind_watcher_does_not_race_devcontainer_frontend_bootstrap() -> None:
    tasks = json.loads(read(VSCODE_TASKS))
    watcher = next(task for task in tasks['tasks'] if task.get('label') == 'KAORI: Watch Tailwind CSS')

    assert watcher['command'] == 'npm run watch-css'
    assert watcher['isBackground'] is True
    assert watcher.get('runOptions', {}).get('runOn') != 'folderOpen'


def test_devcontainer_frontend_bootstrap_repairs_generated_output_permissions() -> None:
    source = read(ENSURE_FRONTEND)

    assert 'repair_frontend_output_permissions()' in source
    assert "'app/static/css'" in source
    assert "'app/static/fonts'" in source
    assert "'app/static/vendor'" in source
    assert 'sudo chown -R "$(id -u):$(id -g)"' in source
    assert source.rindex('repair_frontend_output_permissions') < source.index('npm run prepare-frontend')


def test_development_image_owns_private_fontconfig_cache() -> None:
    source = read(DOCKERFILE)
    development = source.split('FROM base AS development\n', 1)[1].split('FROM node:', 1)[0]
    assert 'ENV XDG_CACHE_HOME=/tmp/.cache' in development
    assert (
        development.index('useradd --create-home --uid 1000')
        < development.index('install -d -o vscode -g vscode -m 0700 /tmp/.cache')
        < development.index('USER vscode')
    )
    assert 'FROM development AS development-editor' in source
    production = source.split('FROM base AS production', 1)[1]
    assert 'ENV XDG_CACHE_HOME=/tmp/.cache' in production
    assert 'install -d -o vscode' not in production
    assert 'USER kaori' in production

    production_compose = read(ROOT / 'compose.production.yml')
    assert 'XDG_CACHE_HOME: /tmp/.cache' in production_compose
    reports_worker = service_section(production_compose, 'reports-worker')
    assert 'read_only: true' in reports_worker
    assert 'tmpfs:' in reports_worker
    assert '/tmp:rw,noexec,nosuid' in reports_worker


def test_development_image_keeps_recursive_dev_requirements_available() -> None:
    dockerfile = read(DOCKERFILE)
    dev_requirements = read(DEV_REQUIREMENTS)

    base_requirements = read(ROOT / 'requirements/base.txt')

    # The generated dev lock is now a complete transitive lock. It must
    # contain every exact runtime pin, not defer to an overlay include.
    base_pins = {line for line in base_requirements.splitlines() if line.strip() and not line.startswith('#')}
    dev_pins = {line for line in dev_requirements.splitlines() if line.strip() and not line.startswith('#')}
    assert '-r base.txt' not in dev_requirements
    assert base_pins <= dev_pins
    assert all('==' in pin for pin in dev_pins)

    development = dockerfile.split('FROM base AS development', 1)[1].split('\nFROM node:', 1)[0]
    assert 'COPY requirements/base.txt requirements/dev.txt /tmp/requirements/' in development
    assert 'python -m pip install -r /tmp/requirements/dev.txt' in development


def test_devcontainer_browser_matches_the_pinned_ci_playwright_runtime() -> None:
    dockerfile = read(DOCKERFILE)
    development = dockerfile.split('FROM base AS development', 1)[1].split('\nFROM node:', 1)[0]
    ci_dockerfile = read(ROOT / '.github/ci/Dockerfile')

    assert 'playwright==1.62.0' in read(DEV_REQUIREMENTS)
    assert 'ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright' in development
    assert 'PLAYWRIGHT_BROWSERS_PATH=/ms-playwright' in ci_dockerfile
    assert 'python -m playwright install --with-deps chromium' in development
    assert 'python -m playwright install --with-deps chromium' in ci_dockerfile
    assert 'chmod -R a+rX /ms-playwright' in development
    assert (
        development.index('python -m pip install -r /tmp/requirements/dev.txt')
        < development.index('python -m playwright install --with-deps chromium')
        < development.index('USER vscode')
    )
    assert 'python -m playwright install' not in dockerfile.split('FROM base AS production', 1)[1]


def test_development_docs_define_one_canonical_compose_boundary() -> None:
    development = read(ROOT / 'docs' / 'DEVELOPMENT.md')
    running = read(ROOT / 'docs' / 'RUNNING.md')
    combined = development + '\n' + running

    config = json.loads(read(DEVCONTAINER))
    assert config['shutdownAction'] == 'none'
    assert config['runServices'] == ['workspace']
    assert config['dockerComposeFile'] == ['../secrets/devcontainer/compose.vscode-workspace.json']

    assert 'workspace-only Compose model' in combined
    assert 'shutdownAction' in development
    assert 'native host lifecycle' in development
    assert 'Do not use plain `docker compose down`' in development
    assert 'docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml' not in development


def test_devcontainer_beat_uses_shared_worker_readiness_before_starting() -> None:
    beat = service_section(read(DEV_COMPOSE), 'beat')
    assert beat.index('python -m scripts.devcontainer.worker_readiness') < beat.index('exec celery')
    common = read(ROOT / 'scripts/devcontainer/fresh-common.sh')
    assert 'python -m scripts.devcontainer.worker_readiness' in common


def test_development_postgres_bootstrap_is_image_owned_and_health_gated() -> None:
    ordinary = service_section(read(DEV_COMPOSE), 'db')
    fresh = service_section(read(ROOT / '.devcontainer/compose.fresh-openbao.yml'), 'db')
    image = read(ROOT / '.devcontainer/Dockerfile.postgres')
    readiness = read(ROOT / '.devcontainer/postgres-ready.sh')
    context = read(ROOT / '.devcontainer/Dockerfile.postgres.dockerignore')
    assert 'target: application' in ordinary and 'target: native' in fresh
    assert '/docker-entrypoint-initdb.d/' not in ordinary + fresh
    assert 'COPY --chmod=0755 .devcontainer/postgres-init/01-kaori-roles.sh' in image
    assert 'COPY --chmod=0755 .devcontainer/postgres-init/02-kaori-secret-store-fresh.sh' in image
    assert 'COPY --chmod=0644 deploy/server/secret-store/prepare-storage-database.sql' in image
    assert 'kaori-postgres-ready' in ordinary
    assert 'pg_isready -q -h 127.0.0.1' in readiness
    assert 'kaori_migrator' in readiness and 'kaori_runtime' in readiness
    assert "to_regclass('public.openbao_kv_store') IS NOT NULL" in readiness
    assert context.startswith('# Strict build context')
    assert '**\n' in context and 'secrets/' not in context
    install = read(ROOT / 'scripts/devcontainer/fresh-install.sh')
    assert 'up -d --build --wait db redis' in install


def test_default_native_devcontainer_uses_host_lifecycle_and_existing_f5() -> None:
    config = json.loads(read(DEVCONTAINER))
    assert config['initializeCommand'] == ['python', '${localWorkspaceFolder}/.devcontainer/initialize-portable.py']
    assert config['runServices'] == ['workspace']
    assert config['waitFor'] == 'postStartCommand'
    assert config['updateRemoteUserUID'] is False
    assert config['forwardPorts'] == [5000]
    assert config['dockerComposeFile'] == ['../secrets/devcontainer/compose.vscode-workspace.json']
    portable = read(ROOT / '.devcontainer/initialize-portable.py')
    assert 'CREATE_NEW_CONSOLE' in portable and 'osascript' in portable
    assert 'kaori-portable-operator-' in portable
    assert 'editor-config' in read(ROOT / 'scripts/devcontainer/fresh-compose.sh')
    assert '/var/run/docker.sock' not in read(DEV_COMPOSE)
    host = read(ROOT / '.devcontainer/initialize-native.sh')
    assert 'launch_private install' in host and 'launch_private start' in host
    assert 'wt.exe' in host and '--private-terminal' in host
    assert 'docker.sock:' not in host
    assert 'KAORI_NATIVE_HOST_READY=PASS' in host
    assert 'KAORI_DEVCONTAINER_READY=PASS' in read(ROOT / '.devcontainer/post-start.sh')
    assert 'development-editor' in read(DOCKERFILE)
    assert 'target: development-editor' in read(ROOT / '.devcontainer/compose.fresh-openbao.yml')


def test_native_postgres_image_admits_actual_bootstrap_reader() -> None:
    image = read(ROOT / '.devcontainer/Dockerfile.postgres')
    native = image.split('FROM application AS native', 1)[1]
    assert native.index('install -d -o root -g root -m 0755 /opt/kaori-secret-store') < native.index(
        'COPY --chmod=0644'
    )
    assert native.index('COPY --chmod=0644') < native.index('RUN chmod 0755 /opt/kaori-secret-store')
    assert native.index('RUN chmod 0755 /opt/kaori-secret-store') < native.index('USER postgres')
    checks = native.split('USER postgres', 1)[1].split('USER root', 1)[0]
    assert 'test -x /opt/kaori-secret-store' in checks
    for script in ('01-kaori-roles.sh', '02-kaori-secret-store-fresh.sh'):
        assert f'test -r /docker-entrypoint-initdb.d/{script}' in checks
        assert f'test -x /docker-entrypoint-initdb.d/{script}' in checks
    for asset in (
        'prepare-storage-database.sql',
        'provision-storage-schema.sql',
        'verify-storage-schema.sql',
        'verify-storage-transport.sql',
    ):
        assert asset in checks
    assert 'test -r "/opt/kaori-secret-store/$asset"' in checks
    assert 'head -c 1 "/opt/kaori-secret-store/$asset" >/dev/null' in checks
    assert native.rstrip().endswith('USER root')
    readiness = read(ROOT / '.devcontainer/postgres-ready.sh')
    assert 'dedicated storage readiness query failed' in readiness

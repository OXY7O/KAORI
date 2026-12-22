"""#1405 DevContainer PostgreSQL least-privilege runtime source contracts.

Source and parsed Compose contract regression; no live database or Docker required.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
COMPOSE = ROOT / '.devcontainer' / 'compose.devcontainer.yml'
PROVISION = ROOT / 'scripts' / 'devcontainer' / 'provision_postgres_runtime_role.sql'
INIT_DB = ROOT / 'scripts' / 'init_db.sh'
EXAMPLE = ROOT / '.env.example'
RUNBOOK = ROOT / 'docs' / 'operations' / 'devcontainer-postgres-runtime-role.md'


def _services(compose: str) -> dict[str, str]:
    import re

    values: dict[str, str] = {}
    for section in re.split(r'(?=^  [a-z0-9-]+:\n)', compose, flags=re.MULTILINE):
        matched = re.match(r'^  ([a-z0-9-]+):\n', section)
        if matched:
            values[matched.group(1)] = section
    return values


class ComposeContractLoader(yaml.SafeLoader):
    """Read Compose mappings with the existing Compose override tag."""


def _construct_override(loader, node):
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    raise yaml.constructor.ConstructorError(None, None, 'Unsupported Compose override node', node.start_mark)


ComposeContractLoader.add_constructor('!override', _construct_override)


def test_devcontainer_all_runtime_services_use_canonical_non_owner_database_url() -> None:
    compose = COMPOSE.read_text()
    services = _services(compose)
    parsed = yaml.load(compose, Loader=ComposeContractLoader)['services']
    native_source = (ROOT / '.devcontainer/compose.fresh-native.yml').read_text()
    native = yaml.load(native_source, Loader=ComposeContractLoader)['services']

    native_db_files = native['db']['env_file']
    assert isinstance(native_db_files, list)
    assert len(native_db_files) == 3
    assert native_db_files[0].endswith('/postgres-credentials/postgres-bootstrap.env')
    assert native_db_files[1].endswith('/postgres-credentials/postgres-migrate.env')
    assert native_db_files[2] == '${KAORI_FRESH_DB_ENV_FILE:?Supply fresh dedicated storage credentials}'
    assert not any('secrets/devcontainer/' in entry for entry in native_db_files)
    assert compose.startswith('name: kaori-dev\n')
    assert len(services) >= 14
    expected = {
        'workspace',
        'inventory-worker',
        'registry-security-worker',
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
    assert expected <= services.keys()
    for service in expected:
        section = services[service]
        env = parsed[service]['environment']
        assert env['APP_ENV'] == 'development'
        assert env['DATABASE_URL'] == '${DATABASE_URL:-}'
        assert env['REDIS_URL'] == 'redis://redis:6379/0'
        assert env['CELERY_BROKER_URL'] == 'redis://redis:6379/1'
        assert env['CELERY_RESULT_BACKEND'] == 'redis://redis:6379/3'
        assert env['RATELIMIT_STORAGE_URI'] == 'redis://redis:6379/2'
        assert env['POSTGRES_HOST'] == 'db'
        assert env['POSTGRES_INTERNAL_PORT'] == 5432
        assert 'POSTGRES_PASSWORD' not in env
        assert 'KAORI_MIGRATOR_PASSWORD' not in env
        assert 'KAORI_RUNTIME_PASSWORD' not in env
        native_env = native[service]['environment']
        assert native_env['DATABASE_URL_SOURCE'] == 'protected-file'
        assert native_env['DATABASE_URL'] == ''
        assert native_env['DATABASE_MATERIAL_FILE'] == '/run/kaori/startup/postgresql-runtime.json'
        assert native_env['KAORI_CONFIG_ENV_MODE'] == 'process'
        assert 'KAORI_DEV_RUNTIME_DATABASE_URL' not in section
        assert 'DATABASE_URL: postgresql://${POSTGRES_USER' not in section
        if service == 'workspace':
            assert 'WAIT_FOR_DB: "false"' in section
        else:
            assert 'WAIT_FOR_SCHEMA: "true"' in section
    assert 'db' in services and 'db-bootstrap' in services
    for service in ('db-first-run', 'db-bootstrap'):
        env = parsed[service]['environment']
        assert env['APP_ENV'] == 'development'
        assert env['DATABASE_URL'] == '${DATABASE_URL:-}'
        assert env['REDIS_URL'] == 'redis://redis:6379/0'
        assert env['CELERY_BROKER_URL'] == 'redis://redis:6379/1'
        assert env['CELERY_RESULT_BACKEND'] == 'redis://redis:6379/3'
        assert env['WAIT_FOR_DB'] == 'true'
        assert env['WAIT_FOR_SCHEMA'] == 'false'
        assert ('RATELIMIT_STORAGE_URI' in env) == (service == 'db-bootstrap')
        assert native[service]['environment']['DATABASE_URL_SOURCE'] == 'protected-file'


def test_devcontainer_role_provisioning_is_transactional_and_not_data_destructive() -> None:
    sql = PROVISION.read_text()
    assert 'BEGIN;' in sql and 'COMMIT;' in sql
    assert "current_database() <> 'kaori'" in sql
    assert 'application_name' in sql
    assert 'kaori-devcontainer-role-provision' in sql
    assert 'CREATE ROLE kaori_runtime' in sql
    assert 'NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE' in sql
    assert 'GRANT SELECT, INSERT, UPDATE, DELETE' in sql
    assert 'ON ALL TABLES IN SCHEMA public' in sql
    assert 'ON ALL SEQUENCES IN SCHEMA public' in sql
    assert 'REVOKE ALL PRIVILEGES' in sql
    assert 'ON TABLE public.capsule_handoff_ledger_events TO kaori_runtime' in sql
    assert 'GRANT SELECT, INSERT' in sql
    for denied in ('UPDATE', 'DELETE', 'TRUNCATE'):
        assert (f"has_table_privilege('kaori_runtime', 'public.capsule_handoff_ledger_events', '{denied}')") in sql
    assert "has_schema_privilege('kaori_runtime', 'public', 'CREATE')" in sql
    assert 'ALTER DEFAULT PRIVILEGES' not in '\n'.join(
        line for line in sql.splitlines() if not line.lstrip().startswith('--')
    )
    for statement in ('DROP DATABASE', 'DROP TABLE', 'TRUNCATE TABLE', 'DELETE FROM'):
        assert statement not in '\n'.join(line for line in sql.splitlines() if not line.lstrip().startswith('--'))


def test_postgresql_provisioning_role_record_does_not_shadow_current_role() -> None:
    sql = PROVISION.read_text()
    assert 'v_role_flags record;' in sql
    assert sql.count('INTO v_role_flags FROM pg_roles') == 2
    assert 'current_role record;' not in sql
    assert 'current_role.' not in sql


def test_post_cutover_initialization_requires_ephemeral_owner_database_url() -> None:
    source = INIT_DB.read_text()
    assert 'KAORI_DEV_RUNTIME_DATABASE_URL' not in source
    assert 'KAORI_DB_MIGRATION_URL' in source
    assert 'DATABASE_URL="$KAORI_DB_MIGRATION_URL" flask --app run:app db upgrade' in source
    assert 'do not migrate as application runtime' in source
    assert 'Use the controlled db-bootstrap service for grants and application administrator.' in source
    assert 'flask --app run:app bootstrap-admin' not in source
    assert 'flask --app run:app seed-rbac' not in source
    assert 'if [ "${1:-}" != "--schema-only" ]; then' in source


def test_devcontainer_runbook_requires_backup_and_explicit_operator_cutover() -> None:
    example = EXAMPLE.read_text()
    guide = RUNBOOK.read_text()
    assert 'KAORI_DEV_RUNTIME_DATABASE_URL=' not in example
    assert 'DATABASE_URL=' not in example
    assert 'KAORI_DB_MIGRATION_URL=' not in example
    assert 'pg_dump' in guide and 'pg_restore --list' in guide
    assert r'\password kaori_runtime' in guide
    assert 'ALTER ROLE kaori_runtime LOGIN;' in guide
    assert 'postgresql://kaori_runtime:' in guide
    assert 'no blanket ALTER DEFAULT PRIVILEGES' in guide
    assert 'read-only' in guide
    assert 'down --volumes' in guide
    assert 'compromised' in guide.lower()
    assert 'No migration, provisioning SQL or runtime cutover was executed' in guide


def test_devcontainer_initialization_only_auto_bootstraps_virgin_schema() -> None:
    import json

    config = json.loads((ROOT / '.devcontainer/devcontainer.json').read_text())
    assert config['initializeCommand'] == ['python', '${localWorkspaceFolder}/.devcontainer/initialize-portable.py']
    assert config['dockerComposeFile'] == ['../secrets/devcontainer/compose.vscode-workspace.json']
    assert config['runServices'] == ['workspace']

    portable = (ROOT / '.devcontainer/initialize-portable.py').read_text()
    operator = (ROOT / '.devcontainer/portable-operator.sh').read_text()
    native_host = (ROOT / '.devcontainer/initialize-native.sh').read_text()

    assert "operator_args(socket_source, identity, image, 'observe')" in portable
    assert 'observed in {42, 43}' in portable
    assert "action = 'install' if observed == 42 else 'start'" in portable
    assert 'private_terminal(' in portable
    assert 'private console required' in portable
    assert 'final native editor admission failed' in portable
    assert 'exec bash .devcontainer/initialize-native.sh --portable-action "$action"' in operator
    assert 'portable private terminal required' in native_host
    assert 'incomplete native installation; preserve partial state' in native_host
    stopped_runtime = native_host.split('if [[ "$ready" != true ]]; then', 1)[1].split(
        'elif portable_editor_refresh_required', 1
    )[0]
    source_gate = 'portable_editor_source_compatible "$installed_sha" "$current_sha" ||'
    assert source_gate in stopped_runtime
    assert 'explicit native transition required; no implicit migration or reset' in stopped_runtime
    assert stopped_runtime.index(source_gate) < stopped_runtime.index('launch_private start')
    assert 'pending native transaction; inspect before reopening' in native_host
    assert 'exec bash "$root/kaori" install --project "$project" --port "$port" --editor' in native_host
    assert 'exec bash "$root/kaori" start --project "$project" --editor' in native_host
    compose = COMPOSE.read_text()
    db_block = _services(compose)['db']
    operator_block = _services(compose)['db-bootstrap']
    first_run_block = _services(compose)['db-first-run']
    assert 'POSTGRES_PASSWORD: !reset null' not in db_block
    assert 'postgres-bootstrap.env' in db_block
    assert 'postgres-migrate.env' in db_block
    assert 'environment: !override' in db_block
    assert 'POSTGRES_PASSWORD_FILE' not in db_block
    assert 'dockerfile: .devcontainer/Dockerfile.postgres' in db_block
    assert 'target: application' in db_block
    assert '/docker-entrypoint-initdb.d/' not in db_block
    assert 'kaori-postgres-ready' in db_block

    image = (ROOT / '.devcontainer/Dockerfile.postgres').read_text()
    assert 'COPY --chmod=0755 .devcontainer/postgres-init/01-kaori-roles.sh' in image
    assert 'profiles: [operator-bootstrap]' in operator_block
    assert 'postgres-migrate.env' in operator_block
    assert 'postgres-bootstrap.env' not in operator_block
    assert 'db-bootstrap' not in _services(compose)['workspace']
    assert 'restart: "no"' in first_run_block
    assert 'scripts/devcontainer/auto-bootstrap-db.sh' in first_run_block
    assert 'postgres-migrate.env' in first_run_block
    assert 'postgres-bootstrap.env' not in first_run_block
    assert 'db-first-run' not in _services(compose)['workspace']


def test_auto_bootstrap_guard_never_migrates_existing_schema() -> None:
    source = (ROOT / 'scripts/devcontainer/auto-bootstrap-db.sh').read_text()
    assert "runtime.username != 'kaori_runtime'" in source
    assert "runtime.host != 'db'" in source
    assert "runtime.database != 'kaori'" in source
    for table in (
        'pg_catalog.pg_class',
        'pg_catalog.pg_proc',
        'pg_catalog.pg_type',
        'pg_catalog.pg_namespace',
        'pg_catalog.pg_extension',
    ):
        assert table in source
    assert 'existing)' in source and 'virgin)' in source
    assert 'No automatic migration' in source
    assert 'exec sh scripts/devcontainer/bootstrap-db.sh' in source
    for forbidden in ('DROP DATABASE', 'TRUNCATE', 'down --volumes'):
        assert forbidden not in source


def test_devcontainer_role_init_and_secret_preparation_are_non_elevated() -> None:
    init = (ROOT / '.devcontainer/postgres-init/01-kaori-roles.sh').read_text()
    prep = (ROOT / '.devcontainer/prepare-postgres-env.py').read_text()
    assert 'CREATE ROLE kaori_migrator LOGIN NOSUPERUSER' in init
    assert 'CREATE ROLE kaori_runtime LOGIN NOSUPERUSER' in init
    assert 'ALTER DATABASE kaori OWNER TO kaori_migrator' in init
    assert 'ALTER SCHEMA public OWNER TO kaori_migrator' in init
    # PostgreSQL 16 psql must consume role passwords inside its process,
    # not via -v command-line arguments discoverable from process lists.
    assert '\\getenv migrator_password KAORI_MIGRATOR_PASSWORD' in init
    assert '\\getenv runtime_password KAORI_RUNTIME_PASSWORD' in init
    assert '-v "migrator_password=' not in init
    assert '-v "runtime_password=' not in init
    assert '--set=ON_ERROR_STOP=1' in init
    assert 'PASSWORD %L' in init
    assert 'GRANT CONNECT ON DATABASE kaori TO kaori_runtime' in init
    assert 'GRANT USAGE ON SCHEMA public TO kaori_runtime' in init
    assert 'flask' not in init and 'alembic' not in init.lower()
    assert "ROOT = Path('/workspace')" in prep
    assert "SECRET_DIR = ROOT / 'secrets' / 'devcontainer'" in prep
    assert "PG_DATA = Path('/pgdata')" in prep
    assert 'os.O_EXCL' in prep
    assert "'POSTGRES_PASSWORD'" in prep
    assert "PG_DATA = Path('/pgdata')" in prep
    assert 'if data_exists and not credentials_exist:' in prep
    assert (
        'postgres-bootstrap.env.example' in (ROOT / '.devcontainer/examples/postgres-bootstrap.env.example').as_posix()
    )

    assert "drop_value(source, 'KAORI_DEV_RUNTIME_DATABASE_URL')" in prep


def test_devcontainer_operator_bootstrap_image_has_mfa_dependency_and_rebuild_runbook() -> None:
    requirements = (ROOT / 'requirements/base.txt').read_text()
    dockerfile = (ROOT / 'Dockerfile').read_text()
    compose = COMPOSE.read_text()
    app_qr = (ROOT / 'app/access/authentication/mfa/qr.py').read_text()
    guide = (ROOT / 'docs/operations/devcontainer-postgres-first-run.md').read_text()
    pki_guide = (ROOT / 'docs/design/patterns/KUBERNETES_INTERNAL_CERTIFICATES_EVIDENCE_IMPORT.md').read_text()

    assert 'qrcode==8.2' in requirements
    assert 'import qrcode' in app_qr
    assert 'COPY requirements/base.txt /tmp/requirements/base.txt' in dockerfile
    assert 'python -m pip install -r /tmp/requirements/base.txt' in dockerfile
    assert 'FROM base AS development' in dockerfile

    bootstrap = _services(compose)['db-bootstrap']
    assert 'dockerfile: Dockerfile' in bootstrap
    assert 'target: development' in bootstrap

    command_prefix = 'docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml'
    assert f'{command_prefix} build db-bootstrap' in guide
    assert f'{command_prefix} run --rm db-bootstrap python -c "import qrcode;' in guide
    upgrade_command = f'{command_prefix} run --rm db-bootstrap sh scripts/devcontainer/bootstrap-db.sh --upgrade-only'
    assert upgrade_command in guide
    assert 'No Alembic upgrade' in guide
    assert 'devcontainer-postgres-first-run.md' in pki_guide
    assert 'no schema migration completed' in pki_guide


def test_devcontainer_operator_bootstrap_orders_schema_grants_and_app_admin() -> None:
    command = (ROOT / 'scripts/devcontainer/bootstrap-db.sh').read_text()
    grants = (ROOT / 'scripts/devcontainer/grant_postgres_runtime.sql').read_text()
    auth = (ROOT / 'app/templates/access/authentication/setup_required.html').read_text()
    assert command.index('scripts/init_db.sh --schema-only') < command.index('grant_postgres_runtime.sql')
    assert command.index('grant_postgres_runtime.sql') < command.index('flask --app run:app bootstrap-admin')
    assert 'PGPASSWORD="$migration_password"' in command
    assert 'unset migration_password KAORI_DB_MIGRATION_URL' in command
    assert "db.engine.url.username == 'kaori_runtime'" in command
    assert 'REVOKE ALL PRIVILEGES ON TABLE public.capsule_handoff_ledger_events' in grants
    assert 'REVOKE ALL PRIVILEGES ON TABLE public.alembic_version' in grants
    assert 'GRANT SELECT ON TABLE public.alembic_version TO kaori_runtime' in grants
    assert "has_table_privilege('kaori_runtime', 'public.alembic_version', 'UPDATE')" in grants
    assert "has_schema_privilege('kaori_runtime', 'public', 'CREATE')" in grants
    assert 'ALTER DEFAULT PRIVILEGES' not in grants
    assert "config.get('APP_ENV') == 'development'" in auth
    assert "config.get('DEBUG', false) and not config.get('TESTING', false)" not in auth
    assert 'docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml run --rm db-bootstrap' in auth


def test_workers_and_beat_wait_for_runtime_immutable_ledger_admission() -> None:
    waiter = (ROOT / 'scripts/wait_for_db.py').read_text()
    assert '_runtime_database_admitted(database_url)' in waiter
    assert "'kaori_migrator', 'MEMBER'" in waiter
    assert "'tr_capsule_ledger_deny_truncate'" in waiter
    assert 'WHERE is_super_admin = TRUE AND is_active = TRUE' in waiter
    assert 'AND deleted_at IS NULL' in waiter
    assert 'account_is_active = TRUE' not in waiter
    user_model = (ROOT / 'app/models/user.py').read_text()
    assert "account_is_active: Mapped[bool] = mapped_column('is_active'" in user_model
    assert "'public.capsule_handoff_ledger_events', 'UPDATE'" in waiter
    assert "NOT has_table_privilege(current_user, 'public.alembic_version', 'UPDATE')" in waiter
    assert 'if current_heads == expected_heads:' in waiter


def test_devcontainer_app_environment_template_documents_real_three_file_ownership() -> None:
    example = EXAMPLE.read_text()
    verifier = (ROOT / 'scripts/verify_environment_contract.py').read_text()
    operations = (ROOT / 'docs/operations/devcontainer-postgres-first-run.md').read_text()
    env_guide = (ROOT / 'docs/deployment/ENVIRONMENT_CONFIGURATION.md').read_text()
    host = (ROOT / '.devcontainer/prepare-postgres-env.py').read_text()

    entries = {
        line.split('=', 1)[0]
        for line in example.splitlines()
        if line and not line.lstrip().startswith('#') and '=' in line
    }
    assert {'POSTGRES_DB', 'POSTGRES_USER', 'POSTGRES_PORT'} <= entries
    assert 'POSTGRES_USER=postgres' in example
    assert (
        not {
            'APP_ENV',
            'DATABASE_URL',
            'REDIS_URL',
            'CELERY_BROKER_URL',
            'CELERY_RESULT_BACKEND',
            'RATELIMIT_STORAGE_URI',
        }
        & entries
    )
    for elevated in (
        'POSTGRES_PASSWORD',
        'KAORI_MIGRATOR_PASSWORD',
        'KAORI_RUNTIME_PASSWORD',
        'KAORI_DB_MIGRATION_URL',
        'PGPASSWORD',
        'POSTGRES_PASSWORD_FILE',
        'KAORI_DEV_RUNTIME_DATABASE_URL',
    ):
        assert elevated not in entries
    assert "DEVCONTAINER_BOOTSTRAP_SECRET_KEYS = {'POSTGRES_PASSWORD'}" in verifier
    assert 'leaking_bootstrap' in verifier

    assert 'secrets/devcontainer/postgres-bootstrap.env' in env_guide
    assert 'secrets/devcontainer/postgres-migrate.env' in env_guide
    assert 'postgres-bootstrap.env' in operations
    assert 'postgres-migrate.env' in operations
    assert '## Windows PowerShell: WSL/OneDrive secret permission-denied recovery' in operations
    assert '[System.IO.File]::OpenRead(' in operations
    assert 'config --quiet' in operations
    assert 'run --rm db-bootstrap sh scripts/devcontainer/bootstrap-db.sh --upgrade-only' in operations
    assert 'PASS: trusted, non-superuser migration identity admitted' in operations
    assert 'Never use `flask db upgrade` with the regular' in operations
    assert "drop_value(source, 'POSTGRES_PASSWORD')" in host
    assert "drop_value(source, 'KAORI_DEV_RUNTIME_DATABASE_URL')" in host
    assert "values.get('APP_ENV', 'development') != 'development'" in host
    assert re.search(r"'KAORI_MIGRATOR_PASSWORD',\s*'KAORI_RUNTIME_PASSWORD'", host)


@pytest.mark.parametrize('phase', ('wrong-source', 'success', 'readback-failed'))
def test_exact_portable_migration_dispatch_preserves_owner_checks(tmp_path, phase):
    """Exercise the scoped handoff without touching any database."""
    import subprocess

    trace = tmp_path / 'trace'
    for exe, code in {
        'python': (
            '#!/bin/sh\ncat >/dev/null\nprintf "python %s %s\\n" "$1" "$2" >> "$TRACE"\n'
            'case "$PHASE:$2" in wrong-source:before|readback-failed:after) exit 1;; esac\n'
        ),
        'flask': '#!/bin/sh\nprintf "flask %s\\n" "$*" >> "$TRACE"\n',
    }.items():
        executable = tmp_path / exe
        executable.write_text(code)
        executable.chmod(0o700)
    result = subprocess.run(
        ['sh', str(INIT_DB), '--schema-only', '--portable-6307'],
        env={
            'PATH': f'{tmp_path}:/usr/bin:/bin',
            'TRACE': str(trace), 'PHASE': phase, 'APP_ENV': 'development',
            'DATABASE_URL_SOURCE': 'protected-file', 'KAORI_DB_MIGRATION_URL': 'fixture-only',
        },
        capture_output=True, check=False, text=True,
    )
    assert trace.exists(), result.stderr
    calls = trace.read_text().splitlines()
    assert calls[0] == 'python - before'
    if phase == 'wrong-source':
        assert result.returncode != 0 and len(calls) == 1
    else:
        assert calls == [
            'python - before', 'flask --app run:app db upgrade 20261221_auth_action_proofs',
            'python - after',
        ]
        assert result.returncode == int(phase != 'success')
        assert ('PORTABLE_MIGRATION_READBACK=PASS' in result.stdout) is (phase == 'success')


def test_portable_bootstrap_delegates_only_schema_and_returns_before_global_grants():
    source = (ROOT / 'scripts/devcontainer/bootstrap-db.sh').read_text()
    selector = source.index('if [ "${1:-}" = --portable-6307 ]; then')
    generic = source.index('# Preflight all credentials', selector)
    phase = source[selector:generic]
    assert 'exec sh scripts/init_db.sh --schema-only --portable-6307' in phase
    assert 'GRANT' not in phase and 'seed-rbac' not in phase
    assert generic < source.index('-f scripts/devcontainer/grant_postgres_runtime.sql')

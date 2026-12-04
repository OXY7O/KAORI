"""Pure regression tests for #1427 repo-local ignored DevContainer DB env.

No PostgreSQL/database or Docker daemon is contacted.
"""

from __future__ import annotations

import json
import os
import runpy
import stat
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PREPARE = ROOT / '.devcontainer' / 'prepare-postgres-env.py'


def _sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    namespace = runpy.run_path(str(PREPARE), run_name='kaori_first_run_contract')
    scope = namespace['main'].__globals__
    workspace = tmp_path / 'checkout'
    workspace.mkdir()
    pgdata = tmp_path / 'pgdata'
    pgdata.mkdir()
    secret_dir = workspace / 'secrets' / 'devcontainer'
    scope.update(
        {
            'ROOT': workspace,
            'APP_ENV': workspace / '.env',
            'PG_DATA': pgdata,
            'SECRET_DIR': secret_dir,
            'ADMIN_ENV': secret_dir / 'postgres-bootstrap.env',
            'MIGRATOR_ENV': secret_dir / 'postgres-migrate.env',
            'HOST_OVERRIDES': secret_dir / 'compose.host-overrides.yml',
            'RUNTIME_OVERRIDES': secret_dir / 'compose.runtime-overrides.yml',
            'CANONICAL_OPENBAO': ROOT / '.devcontainer/compose.openbao.yml',
        }
    )
    (workspace / '.env.example').write_text(
        'APP_ENV=development\n'
        'POSTGRES_DB=kaori\n'
        'POSTGRES_USER=postgres\n'
        'DATABASE_URL=postgresql://kaori_runtime:generated-by-devcontainer-initialize-command@db:5432/kaori\n'
        'SECRET_KEY=replace-placeholder\n'
        'INTEGRATION_CREDENTIAL_KEY=\n'
        'ADMIN_PASSWORD=replace-placeholder\n',
        encoding='utf-8',
    )
    monkeypatch.setenv('KAORI_DEV_DOCKER_INIT', '1')
    monkeypatch.delenv('KAORI_DEV_FRESH_NATIVE', raising=False)
    return namespace['main'], scope


def test_local_env_update_preserves_order_deduplicates_and_is_idempotent() -> None:
    settings = runpy.run_path(str(PREPARE), run_name='kaori_env_order_contract')
    set_value = settings['set_value']
    current = '# operator context\nPOSTGRES_DB=old\nAPP_ENV=development\nPOSTGRES_DB=duplicate\n'
    expected = '# operator context\nPOSTGRES_DB=kaori\nAPP_ENV=development\n'
    assert set_value(current, 'POSTGRES_DB', 'kaori') == expected
    assert set_value(expected, 'POSTGRES_DB', 'kaori') == expected
    assert set_value(expected, 'POSTGRES_USER', 'postgres') == expected + 'POSTGRES_USER=postgres\n'


def test_fresh_volume_generates_repo_ignored_credentials_and_runtime_url(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main, s = _sandbox(tmp_path, monkeypatch)
    main()
    runtime = s['APP_ENV'].read_text()
    bootstrap = s['ADMIN_ENV'].read_text()
    migrator = s['MIGRATOR_ENV'].read_text()
    assert 'DATABASE_URL=postgresql://kaori_runtime:' in runtime
    assert 'generated-by-devcontainer-initialize-command' not in runtime
    assert 'POSTGRES_PASSWORD=' not in runtime
    assert 'POSTGRES_PASSWORD=' in bootstrap
    assert 'KAORI_RUNTIME_PASSWORD=' in bootstrap
    assert 'KAORI_MIGRATOR_PASSWORD=' in migrator
    main()
    assert s['APP_ENV'].read_text() == runtime
    assert s['ADMIN_ENV'].read_text() == bootstrap
    assert s['MIGRATOR_ENV'].read_text() == migrator


def test_ignored_compose_host_overlay_is_empty_by_default_and_preserves_operator_mapping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main, scope = _sandbox(tmp_path, monkeypatch)

    main()
    overlay = scope['HOST_OVERRIDES']
    assert overlay.is_file()
    assert overlay.read_text(encoding='utf-8') == 'services: {}\n'

    # Real IP and any operator-owned mapping must survive later initialization.
    operator_content = 'services:\n  workspace:\n    extra_hosts:\n      - "adds.kaori.cloud=192.0.2.10"\n'
    overlay.write_text(operator_content, encoding='utf-8')
    main()
    assert overlay.read_text(encoding='utf-8') == operator_content


def test_ignored_compose_host_overlay_cannot_be_a_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main, scope = _sandbox(tmp_path, monkeypatch)
    scope['SECRET_DIR'].mkdir(parents=True, exist_ok=True)
    override = scope['HOST_OVERRIDES']
    real_file = tmp_path / 'unexpected-host-file'
    real_file.write_text('do not replace', encoding='utf-8')
    override.symlink_to(real_file)

    with pytest.raises(SystemExit, match='must not be a symlink'):
        main()
    assert real_file.read_text(encoding='utf-8') == 'do not replace'


@pytest.mark.parametrize('role', ['kaori', 'postgres', 'kaori_runtime'])
def test_configured_url_without_matching_credentials_is_not_reconciled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, role: str,
) -> None:
    main, s = _sandbox(tmp_path, monkeypatch)
    original = (
        'APP_ENV=development\n'
        f'DATABASE_URL=postgresql://{role}:synthetic-existing@db:5432/kaori\n'
        'ADMIN_EMAIL=custom@example.invalid\n'
    )
    s['APP_ENV'].write_text(original)
    with pytest.raises(SystemExit, match='no matching local credential files'):
        main()
    assert s['APP_ENV'].read_text() == original
    assert not s['SECRET_DIR'].exists()


def test_existing_configured_legacy_bootstrap_user_is_rejected(tmp_path, monkeypatch):
    main, s = _sandbox(tmp_path, monkeypatch)
    original = 'APP_ENV=development\nPOSTGRES_USER=kaori\n'
    s['APP_ENV'].write_text(original)
    with pytest.raises(SystemExit, match='unexpected local PostgreSQL bootstrap username'):
        main()
    assert s['APP_ENV'].read_text() == original
    assert not s['SECRET_DIR'].exists()


@pytest.mark.skipif(os.name == 'nt', reason='POSIX permissions require a POSIX test filesystem')
def test_existing_local_env_is_restricted_before_rejecting_unmatched_credentials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main, s = _sandbox(tmp_path, monkeypatch)
    old = (
        'APP_ENV=development\n'
        'DATABASE_URL=postgresql://kaori:local-previous-secret@db:5432/kaori\n'
        'SECRET_KEY=preserve-me\n'
    )
    config = s['APP_ENV']
    config.write_text(old, encoding='utf-8')
    config.chmod(0o644)

    with pytest.raises(SystemExit, match='no matching local credential files'):
        main()

    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    assert config.read_text(encoding='utf-8') == old
    assert not s['SECRET_DIR'].exists()


@pytest.mark.skipif(os.name == 'nt', reason='POSIX permissions require a POSIX test filesystem')
def test_existing_unchanged_local_env_still_restricts_permissions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main, s = _sandbox(tmp_path, monkeypatch)
    main()
    config = s['APP_ENV']
    expected = config.read_text(encoding='utf-8')
    config.chmod(0o644)

    main()

    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    assert config.read_text(encoding='utf-8') == expected


@pytest.mark.skipif(os.name == 'nt', reason='POSIX permissions require a POSIX test filesystem')
def test_existing_local_env_fails_closed_when_permission_restriction_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main, s = _sandbox(tmp_path, monkeypatch)
    config = s['APP_ENV']
    old = 'APP_ENV=development\nDATABASE_URL=postgresql://kaori:local-previous-secret@db:5432/kaori\n'
    config.write_text(old, encoding='utf-8')
    config.chmod(0o644)
    original_chmod = Path.chmod

    def deny_config_chmod(path: Path, mode: int) -> None:
        if path == config:
            raise PermissionError('host denied chmod')
        original_chmod(path, mode)

    monkeypatch.setattr(Path, 'chmod', deny_config_chmod)
    with pytest.raises(SystemExit, match='cannot secure existing local app configuration'):
        main()
    assert config.read_text(encoding='utf-8') == old
    assert not s['ADMIN_ENV'].exists()
    assert not s['MIGRATOR_ENV'].exists()


def test_preexisting_postgresql_data_never_gets_new_login_credentials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main, s = _sandbox(tmp_path, monkeypatch)
    (s['PG_DATA'] / 'PG_VERSION').write_text('16\n')
    with pytest.raises(SystemExit, match='existing PostgreSQL data'):
        main()
    assert not s['ADMIN_ENV'].exists()
    assert not s['MIGRATOR_ENV'].exists()


def test_partial_cluster_directory_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main, s = _sandbox(tmp_path, monkeypatch)
    (s['PG_DATA'] / 'global').mkdir()
    with pytest.raises(SystemExit, match='nonempty but uninitialized'):
        main()


def test_partial_secrets_and_missing_app_env_are_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main, s = _sandbox(tmp_path, monkeypatch)
    main()
    s['MIGRATOR_ENV'].unlink()
    with pytest.raises(SystemExit, match='incomplete repo-local'):
        main()
    s['MIGRATOR_ENV'].write_text('KAORI_MIGRATOR_PASSWORD=recovered-original-secret\n')
    s['APP_ENV'].unlink()
    with pytest.raises(SystemExit, match='application .env is absent'):
        main()


def test_existing_mismatched_runtime_url_aborts_without_replacement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main, s = _sandbox(tmp_path, monkeypatch)
    main()
    modified = s['APP_ENV'].read_text().replace('kaori_runtime:', 'postgres:')
    s['APP_ENV'].write_text(modified)
    with pytest.raises(SystemExit, match='mismatches existing secrets'):
        main()
    assert s['APP_ENV'].read_text() == modified


@pytest.mark.parametrize(
    'name',
    [
        'KAORI_MIGRATOR_PASSWORD',
        'KAORI_RUNTIME_PASSWORD',
        'KAORI_DB_MIGRATION_URL',
        'PGPASSWORD',
        'POSTGRES_PASSWORD_FILE',
    ],
)
def test_privileged_credentials_refused_in_shared_app_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    main, s = _sandbox(tmp_path, monkeypatch)
    s['APP_ENV'].write_text(f'APP_ENV=development\n{name}=secret\n')
    with pytest.raises(SystemExit, match='must not be present in shared application'):
        main()
    assert not s['ADMIN_ENV'].exists()


def test_untrusted_external_database_url_cannot_be_overwritten(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main, s = _sandbox(tmp_path, monkeypatch)
    s['APP_ENV'].write_text('APP_ENV=development\nDATABASE_URL=postgresql://owner:secret@external.example:5432/prod\n')
    with pytest.raises(SystemExit, match='no matching local credential files'):
        main()
    assert not s['ADMIN_ENV'].exists()


def test_native_windows_docker_command_checks_actual_db_volume() -> None:
    spec = json.loads((ROOT / '.devcontainer/legacy/devcontainer.json').read_text())
    cmd = spec['initializeCommand']
    assert cmd[:3] == ['docker', 'run', '--rm']
    assert 'python:3.12-alpine' in cmd
    assert 'KAORI_DEV_DOCKER_INIT=1' in cmd
    assert 'KAORI_DEV_EXISTING_ONLY=1' in cmd
    assert any('kaori-dev_kaori_postgres_data' in value for value in cmd)
    assert 'db-bootstrap' not in spec['runServices']
    compose = (ROOT / '.devcontainer/compose.devcontainer.yml').read_text()
    assert 'postgres-bootstrap.env' in compose
    assert spec['dockerComposeFile'][-2:] == [
        '../../secrets/devcontainer/compose.host-overrides.yml',
        '../../secrets/devcontainer/compose.runtime-overrides.yml',
    ]
    assert 'postgres-migrate.env' in compose
    assert 'external: true' in compose
    assert 'kaori-dev_kaori_postgres_data' in compose
    assert 'kaori_dev_pg_admin_credentials' not in compose
    assert 'kaori_dev_pg_migrator_credentials' not in compose


def test_live_secret_directory_ignored_by_git_and_docker_build() -> None:
    assert '/secrets/' in (ROOT / '.gitignore').read_text()
    assert '/secrets/' in (ROOT / '.dockerignore').read_text()
    assert (ROOT / '.devcontainer/examples/postgres-bootstrap.env.example').is_file()
    assert (ROOT / '.devcontainer/examples/postgres-migrate.env.example').is_file()


def test_native_reopen_preserves_existing_credential_authority(tmp_path, monkeypatch) -> None:
    main, s = _sandbox(tmp_path, monkeypatch)
    main()
    (s['PG_DATA'] / 'PG_VERSION').write_text('16\n')
    original = s['APP_ENV'].read_text()
    retired = s['RETIRED_NATIVE_KEYS']
    native = '\n'.join(
        line for line in original.splitlines() if line.split('=', 1)[0] not in retired
    ) + '\nKAORI_DEV_RUNTIME_MODE=openbao\n'
    s['APP_ENV'].write_text(native)
    before = {key: s[key].read_bytes() for key in ('ADMIN_ENV', 'MIGRATOR_ENV', 'HOST_OVERRIDES')}
    main()
    main()
    assert s['APP_ENV'].read_text() == native
    assert s['RUNTIME_OVERRIDES'].read_bytes() == s['CANONICAL_OPENBAO'].read_bytes()
    assert all(s[key].read_bytes() == value for key, value in before.items())


def test_native_reopen_refuses_retired_credential_input(tmp_path, monkeypatch) -> None:
    main, s = _sandbox(tmp_path, monkeypatch)
    main()
    (s['PG_DATA'] / 'PG_VERSION').write_text('16\n')
    previous = s['APP_ENV'].read_bytes() + b'KAORI_DEV_RUNTIME_MODE=openbao\n'
    s['APP_ENV'].write_bytes(previous)
    with pytest.raises(SystemExit, match='retired application credential'):
        main()
    assert s['APP_ENV'].read_bytes() == previous
    assert s['RUNTIME_OVERRIDES'].read_text() == 'services: {}\n'


def test_retired_docker_secret_volume_migration_is_not_shipped() -> None:
    assert not (ROOT / '.devcontainer' / 'recover-legacy-postgres-secrets.py').exists()
    initializer = (ROOT / '.devcontainer' / 'devcontainer.json').read_text()
    assert 'recover-legacy-postgres-secrets' not in initializer
    assert 'KAORI_DEV_LEGACY_RECOVERY' not in initializer


def test_no_legacy_env_backup_or_url_reconciliation_helper() -> None:
    source = PREPARE.read_text()
    assert 'application-env-before-three-role.bak' not in source
    assert 'BACKUP_ENV' not in source
    assert 'def valid_local_url(' not in source


def test_legacy_profile_cannot_create_fresh_env(tmp_path, monkeypatch):
    main, scope = _sandbox(tmp_path, monkeypatch)
    monkeypatch.setenv('KAORI_DEV_EXISTING_ONLY', '1')
    with pytest.raises(SystemExit, match='existing-state only'):
        main()
    assert not scope['APP_ENV'].exists()

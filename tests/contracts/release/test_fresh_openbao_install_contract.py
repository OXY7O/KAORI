"""Source regression for the opt-in isolated fresh OpenBao target (#5574)."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def test_fresh_target_never_uses_default_project_or_volume() -> None:
    overlay = (ROOT / '.devcontainer/compose.fresh-openbao.yml').read_text(encoding='utf-8')
    common = (ROOT / 'scripts/devcontainer/fresh-common.sh').read_text(encoding='utf-8')
    wrapper = (ROOT / 'scripts/devcontainer/fresh-compose.sh').read_text(encoding='utf-8')
    installer = (ROOT / 'scripts/devcontainer/fresh-install.sh').read_text(encoding='utf-8')
    default = (ROOT / '.devcontainer/devcontainer.json').read_text(encoding='utf-8')
    assert 'kaori-dev-fresh-' in common
    assert 'env -i' in common
    assert 'name: ${KAORI_FRESH_PROJECT:?' in overlay
    assert overlay.count('ports: !reset []') == 2
    assert '127.0.0.1:' in overlay
    assert 'compose.fresh-openbao.yml' not in default
    assert 'compose.fresh-openbao.yml' in wrapper
    assert '--project-name "$project"' in wrapper
    assert 'project volume or network already exists' in installer
    assert 'fresh checkout must not contain existing ENV or local secrets' in installer
    assert 'prepare-postgres-env.py' in installer
    assert 'run --rm --no-deps db-first-run' not in installer
    assert 'FRESH_NATIVE_PREINIT=PASS' in installer
    assert 'volume rm' not in installer
    assert 'down -v' not in installer
    assert 'bao operator init' not in installer


def test_fresh_postgres_reuses_guarded_storage_schema_and_transport() -> None:
    init = (ROOT / '.devcontainer/postgres-init/02-kaori-secret-store-fresh.sh').read_text(encoding='utf-8')
    installer = (ROOT / 'scripts/devcontainer/fresh-install.sh').read_text(encoding='utf-8')
    for name in ('prepare-storage-database.sql', 'provision-storage-schema.sql', 'verify-storage-schema.sql'):
        assert name in init
    assert 'KAORI_SECRET_STORE_FRESH' in init
    assert 'hostssl kaori_secret_store kaori_secret_store samenet scram-sha-256' in init
    assert 'host all kaori_secret_store all reject' in init
    assert 'sslmode=verify-full' in installer
    assert 'verify-storage-transport.sql' in installer
    assert 'PGSSLMODE=disable' in installer
    assert 'FRESH_NATIVE_PREINIT=PASS' in installer


def test_four_scenario_lifecycle_preserves_native_and_migration_boundaries() -> None:
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text(encoding='utf-8')
    installer = (ROOT / 'scripts/devcontainer/fresh-install.sh').read_text(encoding='utf-8')
    assert 'recovery-prepared' in installer
    assert 'verify-internal-openbao-registration' in lifecycle
    assert 'db-bootstrap sh scripts/devcontainer/bootstrap-db.sh --upgrade-only' in lifecycle
    assert 'git -C "$root" switch --detach "$target_sha"' in lifecycle
    assert 'upgrade-pending' in lifecycle
    assert 'worker-recreate-pending' in lifecycle
    assert 'pg_dump -U postgres -d kaori_secret_store' in lifecycle
    assert 'pg_restore -U postgres -d kaori_secret_store --role=kaori_secret_store_owner' in lifecycle
    assert 'stop all source target containers before native recovery' in lifecycle
    assert 'recovery databases are not empty' in lifecycle
    assert 'checkpoint checksum mismatch' in lifecycle
    assert '--single-transaction --exit-on-error' in lifecycle
    assert 'grant_postgres_runtime.sql' in lifecycle
    assert 'bao operator init' not in lifecycle
    assert '--clean' not in lifecycle
    assert 'volume rm' not in lifecycle


def test_isolated_frontend_uses_canonical_build_without_application_secrets() -> None:
    overlay = (ROOT / '.devcontainer/compose.fresh-openbao.yml').read_text(encoding='utf-8')
    builder = overlay.split('  frontend-assets:\n', 1)[1].split('  db:\n', 1)[0]
    assert 'node:22.23.2-bookworm-slim' in builder
    assert 'bash .devcontainer/ensure-frontend.sh && npm run verify-frontend' in builder
    assert 'user: "1000:1000"' in builder
    assert 'env_file:' not in builder
    assert 'depends_on:' not in builder
    assert 'secrets/' not in builder
    assert '- .:/workspace/kaori' not in builder
    assert 'kaori_node_modules:/workspace/kaori/node_modules' in builder
    assert './app/static/vendor/cytoscape:/seed/cytoscape:ro' in builder
    assert './app/static/vendor:/workspace/kaori/app/static/vendor' not in builder
    assert './app/static/fonts:/workspace/kaori/app/static/fonts' not in builder
    assert overlay.count('volumes: *frontend-runtime-volumes') == 11
    assert 'read_only: true' in overlay.split('services:', 1)[0]
    assert 'source: ${KAORI_FRESH_FRONTEND_DIR:?' in overlay
    wrapper = (ROOT / 'scripts/devcontainer/fresh-compose.sh').read_text(encoding='utf-8')
    assert 'KAORI_FRESH_FRONTEND_DIR="$state/frontend"' in wrapper
    common = (ROOT / 'scripts/devcontainer/fresh-common.sh').read_text(encoding='utf-8')
    assert 'run --rm --no-deps frontend-assets' in common
    assert 'test -s /workspace/kaori/app/static/css/output.css' in common
    assert 'git -C "$root" diff --quiet -- app/static/css app/static/vendor app/static/fonts' in common
    assert 'prepare_frontend' not in (ROOT / 'scripts/devcontainer/fresh-install.sh').read_text(encoding='utf-8')
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text(encoding='utf-8')
    assert 'prepare_frontend' in lifecycle
    assert 'legacy ENV lifecycle retired' in lifecycle


def test_native_admission_and_recovery_volume_hygiene() -> None:
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text(encoding='utf-8')
    installer = (ROOT / 'scripts/devcontainer/fresh-install.sh').read_text(encoding='utf-8')
    resume = lifecycle.split('  resume)\n', 1)[1].split('  web|editor)\n', 1)[0]
    assert resume.index('verify_native_ready') < resume.index('prepare_frontend')
    assert resume.index('verify_registration') < resume.index('prepare_frontend')
    assert 'OpenBao is sealed; unseal using original shares' in lifecycle
    assert 'same-cluster peer target' in lifecycle
    assert 'flock -n 8' in lifecycle
    web = lifecycle.split('  web|editor)\n', 1)[1].split('  config-apply|config-rollback)\n', 1)[0]
    editor_branch = web.index('if [[ "$action" = editor ]]; then')
    for gate in (
        'require_same_source',
        'verify_registration',
        'require_native_registration_admission',
        'verify_storage',
        'verify_local_redis',
        'verify_app',
        'prepare_frontend',
        'verify_workers',
    ):
        assert web.index(gate) < editor_branch

    assert resume.index('require_native_registration_admission') < resume.index('prepare_frontend')
    assert web.index('complete resume first') < editor_branch
    assert editor_branch < web.index('EDITOR_HANDOFF=PASS')
    assert web.index('EDITOR_HANDOFF=PASS') < web.index('exit 0')
    assert web.index('exit 0') < web.index('WEB_ADMISSION=PASS')
    assert web.index('WEB_ADMISSION=PASS') < web.index('flask --app run:app run')
    assert 'complete resume first' in web
    assert 'com.docker.compose.volume=kaori_instance_data' in installer
    assert 'docker_local volume inspect "${project}_kaori_instance_data"' in lifecycle


def test_fresh_compose_has_no_legacy_overlay_fallback() -> None:
    wrapper = (ROOT / 'scripts/devcontainer/fresh-compose.sh').read_text(encoding='utf-8')
    installer = (ROOT / 'scripts/devcontainer/fresh-install.sh').read_text(encoding='utf-8')
    common = (ROOT / 'scripts/devcontainer/fresh-common.sh').read_text(encoding='utf-8')
    assert 'legacy ENV Compose target retired' in common
    assert wrapper.index('require_native_target') < wrapper.index('mkdir -p -m 0700')
    assert wrapper.index('require_native_target') < wrapper.index('docker_local compose')
    configuration = (ROOT / 'scripts/devcontainer/configuration.sh').read_text(encoding='utf-8')
    assert configuration.index('require_native_target') < configuration.index('flock -n 7')
    assert 'native_overlay=' not in wrapper
    assert '-f "$root/.devcontainer/compose.fresh-native.yml"' in wrapper
    assert 'init_options=' not in installer
    assert '-e KAORI_DEV_DOCKER_INIT=1 -e KAORI_DEV_FRESH_NATIVE=1' in installer


@pytest.mark.skipif(os.name != 'posix', reason='native isolated adapter requires Linux permissions')
@pytest.mark.parametrize(
    ('scenario', 'expected'),
    [
        ('native', ''),
        ('native-recovery', ''),
        ('legacy', 'legacy ENV Compose target retired'),
        ('wrong-checkout', 'target belongs to another checkout'),
        ('missing-mode', 'invalid native target receipt: install-mode'),
        ('linked-mode', 'invalid native target receipt: install-mode'),
        ('hardlinked-mode', 'invalid native target receipt: install-mode'),
        ('public-receipt', 'invalid native target receipt: web-port'),
        ('public-state', 'private native target state unavailable'),
        ('invalid-port', 'port 5000 is reserved'),
    ],
)
def test_native_target_identity_guard(tmp_path: Path, scenario: str, expected: str) -> None:
    state = tmp_path / 'target'
    state.mkdir(mode=0o700)
    checkout = tmp_path / 'checkout'
    checkout.mkdir()
    receipts = {
        'checkout': str(checkout),
        'install-mode': 'native-recovery' if scenario == 'native-recovery' else 'native',
        'web-port': '5500',
    }
    if scenario == 'legacy':
        receipts['install-mode'] = 'env'
    elif scenario == 'wrong-checkout':
        receipts['checkout'] = str(tmp_path / 'other')
    elif scenario == 'invalid-port':
        receipts['web-port'] = '5000'
    for name, value in receipts.items():
        path = state / name
        path.write_text(value + '\n', encoding='utf-8')
        path.chmod(0o600)
    mode = state / 'install-mode'
    if scenario == 'missing-mode':
        mode.unlink()
    elif scenario == 'linked-mode':
        elsewhere = tmp_path / 'elsewhere'
        mode.rename(elsewhere)
        mode.symlink_to(elsewhere)
    elif scenario == 'hardlinked-mode':
        os.link(mode, tmp_path / 'elsewhere')
    elif scenario == 'public-receipt':
        (state / 'web-port').chmod(0o644)
    elif scenario == 'public-state':
        state.chmod(0o755)
    before = {p.name: p.read_bytes() for p in state.iterdir()}
    result = subprocess.run(
        [
            'bash',
            '-c',
            'set -euo pipefail; source "$1"; root="$2"; state="$3"; project=kaori-dev-fresh-fixture; require_native_target',
            'fixture',
            str(ROOT / 'scripts/devcontainer/fresh-common.sh'),
            str(checkout),
            str(state),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if expected:
        assert result.returncode != 0
        assert expected in result.stderr
    else:
        assert result.returncode == 0, result.stderr
    assert result.stdout == ''
    assert {p.name: p.read_bytes() for p in state.iterdir()} == before


def test_native_postgres_credentials_are_outside_checkout_and_scoped() -> None:
    overlay = (ROOT / '.devcontainer/compose.fresh-native.yml').read_text()
    installer = (ROOT / 'scripts/devcontainer/fresh-install.sh').read_text()
    wrapper = (ROOT / 'scripts/devcontainer/fresh-compose.sh').read_text()
    binding = (ROOT / '.devcontainer/initialize-native.sh').read_text()
    db = overlay.split('  db:\n', 1)[1].split('  redis:\n', 1)[0]
    assert 'env_file: !override' in db
    for name in ('postgres-bootstrap.env', 'postgres-migrate.env'):
        assert '/postgres-credentials/' + name in db
    assert 'KAORI_FRESH_DB_ENV_FILE' in db
    for service in ('db-first-run', 'db-bootstrap'):
        section = overlay.split(f'  {service}:\n', 1)[1].split('\n  native-', 1)[0]
        if service == 'db-first-run':
            section = section.split('\n  db-bootstrap:', 1)[0]
        assert 'env_file: !override' in section
        assert '/postgres-credentials/postgres-migrate.env' in section
        assert 'postgres-bootstrap.env' not in section
    assert 'source: ./secrets/devcontainer/postgres-bootstrap.env' not in overlay
    assert 'target=/run/kaori/postgres-credentials' in installer
    assert 'require_native_db_credentials' in installer
    assert wrapper.index('require_native_db_credentials') < wrapper.index('docker_local compose')
    assert 'require_native_db_credentials' in binding


@pytest.mark.skipif(os.name != 'posix', reason='native isolated adapter requires Linux permissions')
@pytest.mark.parametrize('defect', ['', 'missing', 'public', 'symlink', 'hardlink', 'checkout-copy'])
def test_native_postgres_private_custody(tmp_path: Path, defect: str) -> None:
    root = tmp_path / 'checkout'
    state = tmp_path / 'state'
    directory = state / 'postgres-credentials'
    directory.mkdir(parents=True, mode=0o700)
    (root / 'secrets/devcontainer').mkdir(parents=True)
    for name in ('postgres-bootstrap.env', 'postgres-migrate.env'):
        path = directory / name
        path.write_text('synthetic-only\n')
        path.chmod(0o600)
    asset = directory / 'postgres-bootstrap.env'
    if defect == 'missing':
        asset.unlink()
    elif defect == 'public':
        asset.chmod(0o644)
    elif defect == 'symlink':
        moved = asset.rename(tmp_path / 'other')
        asset.symlink_to(moved)
    elif defect == 'hardlink':
        os.link(asset, tmp_path / 'other')
    elif defect == 'checkout-copy':
        (root / 'secrets/devcontainer' / asset.name).write_text('synthetic-only\n')
    result = subprocess.run(
        [
            'bash',
            '-c',
            'set -euo pipefail; source "$1"; root="$2"; state="$3"; require_native_db_credentials',
            'fixture',
            str(ROOT / 'scripts/devcontainer/fresh-common.sh'),
            str(root),
            str(state),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) == (not defect)
    assert result.stdout == ''
    assert 'synthetic-only' not in result.stderr

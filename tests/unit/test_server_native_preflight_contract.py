"""Source contracts for native candidate fencing; no Docker or host mutation."""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_existing_server_actions_use_shared_mode_fence():
    state = (ROOT / 'deploy/server/release-state.sh').read_text()
    assert 'selected_secret_mode="${KAORI_SERVER_SECRET_MODE:-env}"' in state
    assert 'selected_secret_mode" != "$expected_secret_mode"' in state
    for name in ('deploy', 'verify', 'backup', 'restore', 'rollback'):
        script = (ROOT / f'deploy/server/{name}.sh').read_text()
        assert 'kaori_validate_target_config || fail' in script


def test_native_preflight_renders_only_and_requires_distinct_target():
    script = (ROOT / 'deploy/server/native-preflight.sh').read_text()
    assert 'kaori_validate_target_config native-candidate' in script
    assert 'config --quiet' in script
    assert 'docker image inspect' in script
    assert 'docker pull' not in script
    assert 'docker compose up' not in script
    assert 'KAORI_SECRETS_ENV_FILE' in script
    assert 'compose.native-operator.yml' in script
    deploy = (ROOT / 'deploy/server/deploy.sh').read_text()
    assert '--native-preflight' in deploy
    assert 'native-preflight.sh' in deploy


def test_database_storage_cutover_stays_fenced_before_native_overlay_selection():
    script = (ROOT / 'deploy/server/native-preflight.sh').read_text()
    assert script.index('database S3 cutover not admitted') < script.index('report_active=false')
    assert 'DATABASE_REVISION' in script
    validator = (ROOT / 'scripts/validate_production_env.py').read_text()
    assert "for domain in ('REPORT', 'ARCHIVE'):" in validator
    assert 'database S3 cutover is not admitted' in validator


def _run_database_fence(config: Path) -> subprocess.CompletedProcess[str]:
    source = (ROOT / 'deploy/server/native-preflight.sh').read_text()

    start = '# Default database selector fence.'
    end = '# Native Report activation'

    assert source.count(start) == 1
    assert source.count(end) == 1

    fence = source.split(start, 1)[1].split(end, 1)[0]
    fence = 'report_database_profile=false\n' + fence.split('report_database_profile=false\n', 1)[1]

    assert 'report_database_profile_receipt()' in fence
    assert 'database S3 cutover not admitted' in fence
    assert 'fence could not inspect application config' in fence

    state = config.parent / 'fence-state'
    release = config.parent / 'release.env'

    # This fixture covers the default-denial boundary only.
    # Never enter an approved candidate transaction.
    assert not state.exists() and not state.is_symlink()

    return subprocess.run(
        [
            'bash',
            '-c',
            'set -euo pipefail\n'
            'fail() { printf "%s\\n" "$*" >&2; exit 1; }\n'
            'KAORI_APP_ENV_FILE="$1"\n'
            'KAORI_STATE_DIR="$2"\n'
            'KAORI_ACTIVE_RELEASE_ENV_FILE="$3"\n' + fence + '\n[[ "$report_database_profile" = false ]]\n',
            'fence',
            str(config),
            str(state),
            str(release),
        ],
        env={'PATH': '/usr/bin:/bin'},
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )


@pytest.mark.parametrize('domain', ['REPORT', 'ARCHIVE'])
def test_database_fence_denies_governed_release(tmp_path, domain):
    config = tmp_path / 'app.env'
    config.write_text(f'{domain}_S3_CREDENTIAL_SOURCE=database\n')

    # Presence of governed release authority must deny the
    # native candidate path before inspecting its receipts.
    (tmp_path / 'release.env').write_text('synthetic release\n')

    result = _run_database_fence(config)

    assert result.returncode == 1
    assert 'database S3 cutover not admitted for governed release' in result.stderr


@pytest.mark.parametrize('domain', ['REPORT', 'ARCHIVE'])
@pytest.mark.parametrize(
    'assignment',
    [
        'CREDENTIAL_SOURCE=database',
        'CREDENTIAL_SOURCE=" database "',
        "CREDENTIAL_SOURCE=' database '",
        'CREDENTIAL_SOURCE = DATABASE # comment',
        'DATABASE_REVISION=',
        'DATABASE_REVISION=synthetic',
    ],
)
def test_database_fence_denies_declared_cutover(tmp_path, domain, assignment):
    config = tmp_path / 'app.env'
    config.write_text(f'export {domain}_S3_{assignment}\n')
    result = _run_database_fence(config)
    assert result.returncode == 1
    assert 'database S3 cutover not admitted' in result.stderr


@pytest.mark.parametrize(
    'content',
    [
        '# REPORT_S3_CREDENTIAL_SOURCE=database\n',
        'REPORT_S3_CREDENTIAL_SOURCE=env\n',
        'ARCHIVE_S3_CREDENTIAL_SOURCE=openbao\n',
        'REPORT_STORAGE_BACKEND=local\nARCHIVE_STORAGE_BACKEND=local\n',
        'APP_ENV=production\n',
    ],
)
def test_database_fence_preserves_other_profiles(tmp_path, content):
    config = tmp_path / 'app.env'
    config.write_text(content)
    assert _run_database_fence(config).returncode == 0


def test_database_fence_denies_inspection_failure(tmp_path):
    result = _run_database_fence(tmp_path / 'missing.env')
    assert result.returncode == 1
    assert 'fence could not inspect application config' in result.stderr


@pytest.mark.parametrize(
    'scenario',
    [
        'valid',
        'bundled-image',
        'bundled-volume',
        'wrong-network',
        'wrong-mode',
        'wrong-profile',
        'wrong-config',
        'bootstrap-enabled',
    ],
)
def test_external_infrastructure_target_contract(scenario):
    result = subprocess.run(
        [
            'bash',
            '-c',
            """
set -Eeuo pipefail
source "$1"
target=kaori-app-fixture
cfg=/etc/kaori/targets/$target
state=/var/lib/kaori/targets/$target
KAORI_POSTGRES_DEPLOYMENT_PROFILE=external
KAORI_SERVER_SECRET_MODE=native-candidate
KAORI_COMPOSE_PROJECT=$target
KAORI_NETWORK_NAME=$target
KAORI_INSTANCE_VOLUME=$target-instance
KAORI_REDIS_VOLUME=$target-redis-data
KAORI_STATE_DIR=$state/deploy-state
KAORI_BACKUP_DIR=$state/backups
KAORI_ACTIVE_RELEASE_ENV_FILE=$state/deploy-state/release.env
KAORI_DEPLOY_ENV_FILE=$cfg/deploy.env
KAORI_APP_ENV_FILE=$cfg/app.env
KAORI_SECRETS_ENV_FILE=$cfg/secrets.env
KAORI_TRUST_DIR=$cfg/trust
KAORI_DEPLOY_ROOT=/opt/kaori/targets/$target
KAORI_BUNDLED_FRESH_BOOTSTRAP=false
KAORI_BUNDLED_SCHEMA_CUTOVER=false
case "$2" in
  bundled-image) KAORI_POSTGRES_IMAGE=unexpected ;;
  bundled-volume) KAORI_POSTGRES_VOLUME=unexpected ;;
  wrong-network) KAORI_NETWORK_NAME=other ;;
  wrong-mode) KAORI_SERVER_SECRET_MODE=env ;;
  wrong-profile) KAORI_POSTGRES_DEPLOYMENT_PROFILE=bundled ;;
  wrong-config) KAORI_DEPLOY_ENV_FILE=/etc/kaori/deploy.env ;;
  bootstrap-enabled) KAORI_BUNDLED_FRESH_BOOTSTRAP=true ;;
esac
kaori_validate_external_target_config
if kaori_validate_target_config native-candidate; then exit 9; fi
""",
            'fixture',
            str(ROOT / 'deploy/server/release-state.sh'),
            scenario,
        ],
        capture_output=True,
        text=True,
        check=False,
        env={'PATH': '/usr/bin:/bin'},
    )
    assert (result.returncode == 0) == (scenario == 'valid')


def test_external_preflight_selects_only_infrastructure_and_operator_models():
    source = (ROOT / 'deploy/server/native-preflight.sh').read_text()

    external = source.split('# Render only the dedicated infrastructure', 1)[1]

    infrastructure, remainder = external.split('\n  select_external_runtime_model() {', 1)

    runtime = remainder.split('\n  }\n', 1)[0]

    # Infrastructure admission must not interpolate
    # normal application services or bundled PostgreSQL.
    assert 'compose.external-postgres-infra.yml' in infrastructure
    assert 'compose.external-postgres-operator.yml' in infrastructure
    assert 'compose.server.yml' not in infrastructure
    assert 'compose.production.yml' not in infrastructure
    assert 'compose.external-postgres-runtime.yml' not in infrastructure

    assert 'operator_volumes' in infrastructure
    assert 'recovery_volumes' in infrastructure
    assert 'candidate_volumes' in infrastructure
    assert 'startup_recovery_volumes' in infrastructure
    assert 'registration_volumes' in infrastructure

    assert 'external recovery model contains unexpected services or volumes' in infrastructure
    assert 'external startup recovery model contains unexpected services or volumes' in infrastructure

    # The deferred runtime selector requires exact cluster
    # identity and independently validates its inventory.
    assert 'exact External runtime cluster required' in runtime
    assert 'KAORI_EXTERNAL_RUNTIME_CLUSTER_ID' in runtime
    assert 'compose.production.yml' in runtime
    assert 'compose.external-postgres-infra.yml' in runtime
    assert 'compose.external-postgres-runtime.yml' in runtime
    assert 'compose.server.yml' not in runtime
    assert 'compose.native-startup.yml' not in runtime
    assert 'External runtime model contains unexpected services or volumes' in runtime
    assert 'kaori_production_instance kaori_vps_redis_data' in runtime

    for section in (infrastructure, runtime):
        assert 'config --quiet' in section
        assert 'config --services' in section
        assert 'config --volumes' in section
        assert 'up -d' not in section
        assert 'docker pull' not in section

    assert 'COMPOSE_REMOVE_ORPHANS' in source
    assert 'ambient Compose model or orphan removal override refused' in source

"""Source contracts for native candidate fencing; no Docker or host mutation."""
from pathlib import Path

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

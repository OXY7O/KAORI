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
    fence = source.split('# Database S3 runtime readers', 1)[1].split('# Native Report activation', 1)[0]
    fence = 'if grep -Eiq' + fence.split('if grep -Eiq', 1)[1]
    # Execute only the read-only file inspection block, not the host lifecycle.
    return subprocess.run(
        ['bash', '-c', 'fail() { printf "%s\\n" "$*" >&2; exit 1; }; '
         'KAORI_APP_ENV_FILE="$1";\n' + fence, 'fence', str(config)],
        text=True, capture_output=True, check=False,
    )


@pytest.mark.parametrize('domain', ['REPORT', 'ARCHIVE'])
@pytest.mark.parametrize('assignment', [
    'CREDENTIAL_SOURCE=database',
    'CREDENTIAL_SOURCE=" database "',
    "CREDENTIAL_SOURCE=' database '",
    'CREDENTIAL_SOURCE = DATABASE # comment',
    'DATABASE_REVISION=',
    'DATABASE_REVISION=synthetic',
])
def test_database_fence_denies_declared_cutover(tmp_path, domain, assignment):
    config = tmp_path / 'app.env'
    config.write_text(f'export {domain}_S3_{assignment}\n')
    result = _run_database_fence(config)
    assert result.returncode == 1
    assert 'database S3 cutover not admitted' in result.stderr


@pytest.mark.parametrize('content', [
    '# REPORT_S3_CREDENTIAL_SOURCE=database\n',
    'REPORT_S3_CREDENTIAL_SOURCE=env\n',
    'ARCHIVE_S3_CREDENTIAL_SOURCE=openbao\n',
    'REPORT_STORAGE_BACKEND=local\nARCHIVE_STORAGE_BACKEND=local\n',
    'APP_ENV=production\n',
])
def test_database_fence_preserves_other_profiles(tmp_path, content):
    config = tmp_path / 'app.env'
    config.write_text(content)
    assert _run_database_fence(config).returncode == 0


def test_database_fence_denies_inspection_failure(tmp_path):
    result = _run_database_fence(tmp_path / 'missing.env')
    assert result.returncode == 1
    assert 'fence could not inspect application config' in result.stderr

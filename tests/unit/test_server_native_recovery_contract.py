"""Source-only native server paired checkpoint boundaries."""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / 'deploy/server'


def test_checkpoint_excludes_raw_material_and_stops_source():
    source = (SERVER / 'native-recovery.sh').read_text()
    capture = source.split('capture_native_checkpoint() {', 1)[1].split('validate_native_checkpoint() {', 1)[0]
    assert capture.index('compare_startup_material') < capture.index('drain')
    payload = source.split('write_native_checkpoint_payload() {', 1)[1].split('capture_native_checkpoint() {', 1)[0]
    assert capture.index('stop secret-store') < capture.index('write_native_checkpoint_payload')
    assert capture.index('write_native_checkpoint_payload') < capture.index('stop postgres redis')
    assert payload.index('assert_native_checkpoint_storage_only') < payload.index('pg_dump')
    assert payload.rindex('assert_native_checkpoint_storage_only') > payload.index('sha256sum -c --status')
    assert 'app-config.sha256' in payload
    assert 'sha256sum -c --status' in payload
    assert capture.index('stop postgres redis') < capture.index('latest-native-checkpoint')
    assert 'application.env' not in capture + payload


def test_recovery_fences_source_before_restore_and_never_reinitializes():
    source = (SERVER / 'native-recovery.sh').read_text()
    restore = source.split('restore_native_checkpoint() {', 1)[1].split('resume_native_checkpoint() {', 1)[0]
    assert restore.index('> "$source_state/native-recovery-fence"') < restore.index('pg_restore -U')
    assert restore.index('pg_restore -U') < restore.index('native-restore-data-ready')
    resume = source.split('resume_native_checkpoint() {', 1)[1]
    assert 'pg_restore' not in resume
    assert 'operator init' not in resume
    assert 'native-restore-material-attempted' in resume
    assert '--server-recover' not in resume
    assert 'independent_restore_material_and_certificates_candidate' in resume
    assert 'independent_restore_proxy_admission_candidate' in resume
    assert 'restore runtime admission fenced pending old-credential denial' in resume
    assert (
        'verify_registration'
        in source.split('independent_restore_proxy_admission_candidate() (', 1)[1].split(
            'independent_restore_provider_id() {',
            1,
        )[0]
    )
    assert 'native-recovery-fence' in (SERVER / 'native-lifecycle.sh').read_text()


def test_native_instance_restore_reuses_exclusive_volume_and_extraction_helpers():
    source = (SERVER / 'native-recovery.sh').read_text()
    prepare = source.split('prepare_native_restore_instance_volume() {', 1)[1].split(
        'restore_native_instance_archive() {',
        1,
    )[0]
    assert prepare.index('docker volume ls') < prepare.index('docker volume create')
    assert prepare.index('destination instance volume already exists') < prepare.index('docker volume create')
    assert 'com.docker.compose.volume=kaori_production_instance' in prepare
    extract = source.split('restore_native_instance_archive() {', 1)[1].split(
        'capture_native_checkpoint() {',
        1,
    )[0]
    assert extract.index('private_checkpoint_file') < extract.index('validate_instance_archive')
    assert extract.index('validate_instance_archive') < extract.index('docker run')
    assert '--network none --read-only --cap-drop ALL' in extract
    assert 'filter="data"' in extract
    assert 'path.parts[0] == "celery-beat"' in extract
    assert '< "$archive"' in extract
    restore = source.split('restore_native_checkpoint() {', 1)[1].split('resume_native_checkpoint() {', 1)[0]
    assert restore.index('prepare_native_restore_instance_volume') < restore.index('pg_restore -U')
    assert restore.index('pg_restore -U') < restore.index('restore_native_instance_archive')
    assert restore.index('restore_native_instance_archive') < restore.index('native-restore-data-ready')


@pytest.mark.parametrize(
    ('inventory', 'allowed'),
    [
        ('postgres\nredis', True),
        ('redis\npostgres', True),
        ('postgres\nredis\nsecret-store', False),
        ('postgres\nredis\nworker', False),
        ('postgres\nredis\nredis', False),
        ('postgres', False),
        ('redis', False),
        ('', False),
    ],
)
def test_paired_checkpoint_storage_inventory(inventory, allowed):
    source = (SERVER / 'native-recovery.sh').read_text()
    function = source.split('assert_native_checkpoint_storage_only() {', 1)[1].split(
        'write_native_checkpoint_payload() {', 1
    )[0]
    script = r"""
set -Eeuo pipefail
project=kaori-app-test
mock_inventory="$1"
fail() { printf '%s\n' "$*" >&2; exit 1; }
docker() {
  [[ "$1" = ps && "$2" = --filter && "$3" = "label=com.docker.compose.project=$project" ]] || exit 99
  printf '%s\n' "$mock_inventory"
}
"""
    script += '\nassert_native_checkpoint_storage_only() {' + function + '\nassert_native_checkpoint_storage_only'
    result = subprocess.run(
        ['bash', '-c', script, 'checkpoint-contract', inventory],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == (0 if allowed else 1), result.stderr


@pytest.mark.parametrize(
    ('source_name', 'target_name', 'action', 'external', 'local_port', 'allowed'),
    [
        ('source-a', 'target-a', '--native-restore-qualification', 'false', '', True),
        ('source-a', 'target-b', '--native-restore-qualification', 'false', '', False),
        ('source-a', 'target-a', '--native-restore', 'false', '', False),
        ('source-a', 'target-a', '--native-restore-qualification', 'true', '', False),
        ('source-a', 'target-a', '--native-restore-qualification', 'false', '5500', False),
        ('cloud', 'target-a', '--native-restore-qualification', 'false', '', False),
        ('source-a', 'cloud', '--native-restore-qualification', 'false', '', False),
    ],
)
def test_disposable_restore_pair_scope(tmp_path, source_name, target_name, action, external, local_port, allowed):
    def project_name(name):
        return 'kaori-app-cloud' if name == 'cloud' else f'kaori-app-uat-recovery-{name}'

    source_name = project_name(source_name)
    target_name = project_name(target_name)
    app_env = tmp_path / 'app.env'
    app_env.write_text(f'KAORI_PUBLIC_BASE_URL=https://{source_name}.invalid\n')
    source = (SERVER / 'native-recovery.sh').read_text()
    function = source.split('require_disposable_restore_pair() {', 1)[1].split('\n}\n', 1)[0]
    script = r"""
set -Eeuo pipefail
project="$2"
action="$3"
external_postgres="$4"
KAORI_LOCAL_WEB_PORT="$5"
KAORI_APP_ENV_FILE="$6"
KAORI_NETWORK_NAME="$project"
KAORI_COMPOSE_PROJECT="$project"
report_active=false
archive_active=false
fail() { echo "$*" >&2; exit 1; }
"""
    script += '\nrequire_disposable_restore_pair() {' + function + '\n}\nrequire_disposable_restore_pair "$1" "$2"'
    result = subprocess.run(
        ['bash', '-c', script, 'restore-pair', source_name, target_name, action, external, local_port, str(app_env)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == (0 if allowed else 1), result.stderr


def test_disposable_restore_admission_retains_runtime_fence():
    source = (SERVER / 'native-recovery.sh').read_text()
    validate = source.split('validate_native_checkpoint() {', 1)[1].split('restore_native_checkpoint() {', 1)[0]
    assert validate.index('require_disposable_restore_pair') < validate.index('exec 9<>')
    restore = source.split('restore_native_checkpoint() {', 1)[1].split('resume_native_checkpoint() {', 1)[0]
    assert restore.index('validate_native_checkpoint') < restore.index('> "$source_state/native-recovery-fence"')
    assert restore.index('private terminal and disposable restore target required') < restore.index('check_virgin')
    finish = source.split('finish_native_recovery() {', 1)[1]
    marker = 'NATIVE_DISPOSABLE_RESTORE_QUALIFICATION=PASS'
    assert finish.index('independent_restore_continuity_candidate') < finish.index(marker)
    assert finish.index('NATIVE_DISPOSABLE_RESTORE_QUALIFICATION=PASS') < finish.index('return 0')
    assert finish.index('return 0') < finish.index('restore runtime admission fenced')
    assert finish.index('restore runtime admission fenced') < finish.index('up -d --no-deps --pull never --wait web')


@pytest.mark.parametrize('scenario', ['valid', 'old-drift', 'untrusted-old', 'reuse'])
def test_disposable_restore_original_certificate_preflight(scenario):
    source = (SERVER / 'native-recovery.sh').read_text()
    function = source.split('native_restore_certificate_plan() {', 1)[1].split('\n}\n', 1)[0]
    script = r"""
set -Eeuo pipefail
scenario="$1"
action=--native-restore-qualification
source_project=kaori-app-uat-recovery-source-a
project=kaori-app-uat-recovery-target-a
source_state=/source
checkpoint_hash=hash
cluster=cluster
KAORI_NATIVE_PROVIDER_USER=100:100
fail() { echo "$*" >&2; exit 1; }
require_disposable_restore_pair() { [[ "$1" = "$source_project" && "$2" = "$project" ]]; }
native_checkpoint_certificate_evidence() { echo 'old-checkpoint old-registration'; }
native_proxy_fingerprints() {
  if [[ "$1" = "/etc/kaori/targets/$source_project" ]]; then
    if [[ "$scenario" = old-drift ]]; then echo 'other old-registration'; else echo 'old-checkpoint old-registration'; fi
  elif [[ "$scenario" = reuse ]]; then
    echo 'old-checkpoint new-registration'
  else
    echo 'new-checkpoint new-registration'
  fi
}
openssl() {
  [[ "$1" = verify && "$*" = *"/etc/kaori/targets/$project/secret-store/tls/client-ca.crt"* ]] || exit 99
  [[ "$scenario" != untrusted-old ]]
}
"""
    script += '\nnative_restore_certificate_plan() {' + function + '\n}\nnative_restore_certificate_plan'
    result = subprocess.run(
        ['bash', '-c', script, 'certificate-plan', scenario],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == (0 if scenario == 'valid' else 1), result.stderr
    if scenario == 'valid':
        assert result.stdout.strip() == 'old-checkpoint old-registration new-checkpoint new-registration'


def test_disposable_restore_negative_proof_is_bound_before_qualification():
    source = (SERVER / 'native-recovery.sh').read_text()
    helper = source.split('independent_recover_certificates_candidate() (', 1)[1].split(
        'independent_restore_material_and_certificates_candidate() (', 1
    )[0]
    proof = 'recover-certificates-negative "$cluster" "$old_checkpoint" "$old_registration"'
    receipt = 'record "$KAORI_STATE_DIR/native-restore-credential-negative-verified"'
    assert helper.index('require_disposable_restore_pair') < helper.index('compose.native-recovery-negative.yml')
    assert helper.index('export KAORI_NEGATIVE_SOURCE_PROJECT="$source_project"') < helper.index(proof)
    assert helper.index('native-restore-certificates-attempted') < helper.index(proof) < helper.index(receipt)
    assert helper.index('credential proof custody changed') < helper.index(receipt)
    finish = source.split('finish_native_recovery() {', 1)[1]
    mismatch = 'credential negative proof binding differs'
    marker = 'NATIVE_DISPOSABLE_RESTORE_QUALIFICATION=PASS'
    assert finish.index('independent_restore_continuity_candidate') < finish.index(mismatch)
    assert finish.index(mismatch) < finish.index(marker)
    assert finish.index('return 0') < finish.index('restore runtime admission fenced')

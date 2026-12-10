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

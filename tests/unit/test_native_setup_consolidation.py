"""Cross-component native setup contracts, no live Docker or provider."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / 'deploy/server'


def test_native_identity_and_drain_are_bound_to_actual_runtime():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    assert 'persistent mount identity mismatch' in source
    assert 'docker image inspect' in source
    drain = source.split('drain() {', 1)[1].split('assert_broker_empty() {', 1)[0]
    assert drain.count('assert_broker_empty') == 2
    assert 'unacked_index' in source and 'HLEN' in source


def test_operator_modules_are_packaged_without_default_mounts():
    dockerfile = (ROOT / 'Dockerfile').read_text().split('FROM base AS production', 1)[1]
    assert 'scripts/report_native_publication.py' in dockerfile
    assert 'scripts/report_publication_handoff_writer.py' in dockerfile
    native = (SERVER / 'compose.native-startup.yml').read_text()
    assert 'report-publication-authority' not in native


def test_native_optional_s3_remains_fenced():
    assert 'native optional S3 lifecycle not admitted' in (SERVER / 'native-preflight.sh').read_text()
    source = (SERVER / 'prepare-native-host.py').read_text()
    assert 'ARCHIVE_STORAGE_BACKEND=local' in source


def test_native_queue_and_lock_admission():
    verify = (SERVER / 'verify.sh').read_text()
    assert 'expected ten distinct queues' in verify
    assert 'queue differs from admitted configuration' in verify
    lifecycle = (SERVER / 'native-lifecycle.sh').read_text()
    assert 'exec 8<>"$lock"' in lifecycle
    assert lifecycle.index('flock -n 8') < lifecycle.index('locked target changed during preflight')


def test_runtime_verification_uses_module_execution():
    source = (SERVER / 'verify.sh').read_text()
    assert 'docker exec -w /app "$cid" python -m scripts.server_database_boundary runtime' in source
    assert 'python scripts/server_database_boundary.py runtime' not in source


def test_late_install_resume_requires_original_boundary_and_no_replay():
    source = (SERVER / 'native-resume-install.sh').read_text()
    assert 'original pending install identity differs' in source
    assert 'Beat already created' in source
    assert 'repair changes exceed late-install verifier scope' in source
    assert source.index('--server-compare') < source.index('record "$transition"') < source.index('  drain')
    assert source.index('verify_before_beat') < source.index('up -d --no-deps --pull never beat')
    assert source.index('verify_all') < source.index('record "$qualified"') < source.index('rm -- "$pending"')
    for forbidden in ('operator init', 'native-storage prepare', 'native-startup-provision', 'db-bootstrap-admin', 'pg_restore'):
        assert forbidden not in source

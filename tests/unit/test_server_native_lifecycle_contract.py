"""Source-only native server orchestration boundaries."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / 'deploy/server'


def test_native_install_keeps_pending_before_mutation_and_no_active_release():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    install = source.split('  --native-install)', 1)[1].split('  --native-start)', 1)[0]
    assert install.index('record "$pending"') < install.index('up -d')
    for token in ('native-db-roles', 'native-storage prepare', 'initialize_native_provider', 'native-startup-provision',
                  'migrate', 'db-bootstrap-admin', 'db-verify', 'bootstrap-secret-store --apply', 'verify_all'):
        assert token in install
    assert install.index('verify_all') < install.index('record "$qualified"') < install.index('rm -- "$pending"')
    assert 'active or previous governed release exists' in source
    assert 'docker volume rm' not in source
    assert 'docker compose down' not in source


def test_native_restart_preserves_existing_state_and_reuses_verifier():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    start = source.split('  --native-start)', 1)[1].split('  --native-stop)', 1)[0]
    assert 'require_qualified' in start
    assert 'start postgres redis' in start
    assert 'operator init' not in start
    assert 'up -d' not in start
    assert 'verify_all' in start
    assert '--native-candidate' in (SERVER / 'verify.sh').read_text()
    assert 'native-lifecycle.sh' in (SERVER / 'deploy.sh').read_text()


def test_beat_only_starts_after_worker_and_web_admission():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    install = source.split('  --native-install)', 1)[1].split('  --native-start)', 1)[0]
    assert install.index('verify_before_beat') < install.index('up -d --no-deps --pull never beat')
    start = source.split('  --native-start)', 1)[1].split('  --native-stop)', 1)[0]
    assert start.index('verify_before_beat') < start.index('start beat')
    assert 'verify_container_identity' in start
    verify = (SERVER / 'verify.sh').read_text()
    assert '--native-before-beat' in verify
    assert 'Beat must remain stopped before worker admission' in verify


def test_registration_recovery_reuses_exact_isolated_operator_and_leaves_target_stopped():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    recovery = source.split('  --native-registration-recover)', 1)[1].split('  --native-doctor)', 1)[0]
    assert recovery.index('require_qualified') < recovery.index('rotate-internal-openbao-registration')
    assert 'application writers must be stopped' in recovery
    assert '--server-recovery --cluster-id' in recovery
    assert recovery.index('verify_registration') < recovery.index('stop secret-store postgres redis')
    assert 'operator init' not in recovery and 'migrate' not in recovery
    assert 'CREDENTIAL_DURABILITY=NOT_ADMITTED' in source
